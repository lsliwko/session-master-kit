#!/usr/bin/env python3
"""code-search: local code index (SQLite FTS5 + small call/hierarchy graph, stdlib only, no server, no network).
Part of the session-master kit 9.2.0. Generic: works in any repo; project specifics come from configuration, not code.

Per symbol (class, method, ctor, field, function): file:line, signature, 1-line doc comment. Graph: caller -> callee NAME (no type
resolution: a name match, so common names are noisy), class -> superclass/interfaces, `X.TYPE`-style uses, optional data-file refs.
Readers index declarations, calls and structured entries. Python uses AST with declaration recovery on syntax errors.

  code-search.py index [--root DIR] [--config FILE]   incremental by timestamp, size and content
  code-search.py q "text" [-k 12] [--code|--data]   symbols matching words (camelCase split, BM25; name > owner > doc)
  code-search.py def NAME... [--code|--data]          definitions (`Owner.name` narrows)
  code-search.py show NAME [--pick N] [--lines 120]    source behind a definition (lists choices if ambiguous)
  code-search.py refs NAME... [-n N] [--source]        places of the name grouped as defined, set, tested and used
  code-search.py writers NAME [--no-init] [-n 30]     Java assignments by name, optionally excluding initializers
  code-search.py local ADAPTER TEXT [-k 10]           project-defined records
  code-search.py outline CLASS|FILE [REGEX]           members of a class (or the entries of a data file): line, signature (instead of reading the file)
  code-search.py callers NAME... [-n 30] [--module P] methods that call or refer to (`X::NAME`) NAME (by name)
                                                      `Owner.NAME`: calls of that class first, uncertain ones and other classes below
  code-search.py callees SYMBOL [-n 40]               names called from a method / class (`Owner.method` or `method`)
  code-search.py tree NAME [--down] [--depth 3]        callers of the callers (--down: what it calls) over several levels, in few lines
  code-search.py uses TYPE... [-n 30]                  `TYPE.TYPE` / `new TYPE(` / `TYPE.member` uses + data-file refs; uses of a field
  code-search.py hier CLASS                           superclass chain, interfaces, direct subclasses/implementors
  code-search.py stats

Every query subcommand first runs a quiet incremental index when the last one is older than 15 s (same root as the last `index`;
`--no-index` skips it). `index-watch.py` keeps the index fresh in the background (every 10 s); its rounds set
SMK_SEARCH_NO_METRICS=1 so they write no query metrics. Run `index` once. CLI refresh applies schema and path-pattern changes.

Root: --root, else $SESSION_MASTER_PROJECT_DIR or a provider alias, else the nearest directory with .git or a project-local provider folder, else the current directory.
Indexing the home directory or one of its ancestors requires --force-root.
Configuration (optional): <project>/session-master-kit/session-master-config.json (or .claude/session-master-config.json) "code_search" (or --config
FILE with the same keys, or the object itself):
  "roots":              ["."]            folders (globs, relative to the root) to scan, e.g. ["services/*/src", "lib"]
  "extensions":         [".java", ".py", ".ts", ...]   legacy file types; default includes common code and data formats
  "include_patterns":   ["^src/.*", "[Mm]akefile$"]    regexes on project-relative paths; replaces extensions and include_regex
  "exclude_patterns":   ["^generated/"]               regexes on project-relative paths, added to exclude_regex and built-in exclusions
  "max_bytes":          2000000                        maximum bytes per source file
  "exclude_dirs":       ["node_modules", ".git", "build", ...]   directory NAMES never entered (default list: build/vendor/VCS/IDE dirs)
  "exclude_regex":      ["generated/"]   regexes on the relative path (forward slashes); matching files are skipped
  "include_regex":      []               legacy filter applied with extensions
  "skip_fts_owners":    ["Strings"]      field symbols of these classes stay out of `q` (e.g. thousands of constants); `def` still finds them
  "data_files":         {"include_regex": "\\.xml$", "exclude_regex": "", "roots": ["."], "ref_regex": "<[\\w-]*attribute[\\w-]*\\b[^>]*>\\s*([A-Z]\\w*)"}
                        optional: scan non-code files and record every first capture group as a reference (shown by `uses TYPE`)
  "data_entries":      {"extensions": [".xml", ".properties", ".json", ".yaml"], "xml": {"elements": [{"tag": "item", "name_attr": "id"}]}}
                        optional (off unless the key is present): index data files as key/value ENTRIES (`dent` + FTS `dfts`, separate from code
                        symbols): XML (one entry per file + one per configured element), .properties, JSON/JSON5, YAML. `q` and `def`
                        also search them (`--code` code only, `--data` data only), `outline FILE.xml` lists a file's entries. All keys: data_index.py.
  "db":                 "path"           index file (default .smk/db/code.sqlite of the project)
State dir = $SESSION_MASTER_DIR / $CLAUDE_MASTER_DIR / $GEMINI_MASTER_DIR / $CODEX_MASTER_DIR, else config "state_dir", else ~/.cache/claude-master/<project folder name> (the kit's state dir;
$CODE_SEARCH_DB overrides the file).
Run with `python3 -I`.
"""
import argparse, bisect, json, os, re, sqlite3, sys, time

from smk.base.errors import KitError
from smk import readers as READERS
from smk.base import platform_compat as PC
from smk.project import folders
from smk.search import calls, catalog, copy_index, file_words, ignored, method_tree, moved, paths, places, queries, scan_pool
from smk.search.calls import limited
try:
    import smk_kit_loader as _KL
except ImportError:
    import kit_loader as _KL

KIT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

STOP = set("a an and are as at be by do does for from how i in is it of on or the to what when where which who why with my we our "
           "you your can should this that there into use using need get".split())
FRESH_SECONDS = 15  # queries run a quiet incremental index first when the last index is older than this (--no-index skips)
SCHEMA = 4
PATTERN_KEYS = ("include_patterns", "exclude_patterns")
DEFAULT_EXCLUDE_DIRS = [".git", ".hg", ".svn", ".idea", ".vscode", ".gradle", "node_modules", "bower_components", "vendor", "third_party",
                        "build", "dist", "out", "target", "bin", "obj", "__pycache__", ".venv", "venv", "env", ".tox", ".mypy_cache", ".cache",
                        ".next", "coverage", "site-packages", "output", "outputs", "third-party", "vendors", "external", "deps"]
CFG = {}
ROOT = "."
_DATA_MODULE = []


_PROVIDERS_MODULE = []


def _registry():
    """Return the providers registry (providers/__init__.py in the kit folder), executed once per process and reused."""
    if not _PROVIDERS_MODULE:
        _PROVIDERS_MODULE.append(_KL.providers(KIT_DIR))
    return _PROVIDERS_MODULE[0]


DEFAULT_EXCLUDE_DIRS += [d for d in _registry().project_dirs() if d not in DEFAULT_EXCLUDE_DIRS]	# the hosts' own project folders (.claude, ...)


PROJECTS = _registry().project_registry(KIT_DIR)


def find_project():
    """Return the project root using the shared provider registry."""
    return PROJECTS.folder(PROJECTS.current()) if PROJECTS else _registry().find_project()


COPY = copy_index.target(find_project, KIT_DIR, PROJECTS, sys.argv if __name__ == "__main__" else None)	# SESSION_MASTER_SEARCH_COPY: index and search an agent's working copy
if PROJECTS and __name__ == "__main__" and not COPY:
    PROJECTS.search_cli(os.path.join(KIT_DIR, "code-search.py"), sys.argv)


def main_repo(root):
    """9.4.0: a git worktree (`.git` file "gitdir: <main>/.git/worktrees/<name>") maps to its main checkout, so agents started in a
    worktree share the main project's index instead of building their own."""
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


def rag_dir(root):
    """9.4.0: ONE index per project, shared by the master and every agent: $SESSION_MASTER_RAG_DIR (alias $CLAUDE_RAG_DIR), else .smk/db of the main checkout
    (worktrees resolve to it), else <state dir>/rag; state dir = $SESSION_MASTER_DIR (or a provider's *_MASTER_DIR) or ~/.cache/claude-master/<folder name>."""
    env = _registry().env_rag_dir()
    if env:
        return env
    main = main_repo(root)
    sd = project_config(main).get("state_dir")	# 10.0.0: config "state_dir"
    st = _registry().state_dir(main, {"state_dir": sd})
    return folders.index_folder(main, st)


def _load_kit_config(project, kit_dir):
    """Return the merged kit configuration (JSON5 allowed; session-master-config.json first) via providers/__init__.py in the kit folder.

    The providers module is executed once per process and reused."""
    try:
        return _registry().load_config(project, kit_dir)
    except Exception:
        return {}


def data_module():
    """The data_index module next to this script (executed once per process, no bytecode written), or None when it cannot be loaded."""
    if not _DATA_MODULE:
        prev = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            from smk.search import data_index
            _DATA_MODULE.append(data_index)
        except Exception:
            _DATA_MODULE.append(None)
        finally:
            sys.dont_write_bytecode = prev
    return _DATA_MODULE[0]


def data_cfg():
    """Effective "data_entries" settings (see data_index.normalize), or None when the key is absent, disabled or the module is missing."""
    m = data_module()
    if m is None or "data_entries" not in CFG:
        return None
    return m.normalize(CFG["data_entries"])


def parser_sig():
    """Hash extraction sources so changed readers invalidate the index."""
    folder = os.path.dirname(os.path.abspath(__file__))
    package = os.path.join(KIT_DIR, "smk", "readers")
    sources = [os.path.abspath(__file__), os.path.join(folder, "data_index.py"), os.path.join(folder, "file_words.py")]
    sources.extend(os.path.join(package, name) for name in sorted(os.listdir(package)) if name.endswith(".py"))
    return catalog.parser_signature(*sources)


def project_config(root):
    """10.0.0: <root>/.claude/session-master-config.json, then <root>/session-master-kit/session-master-config.json on top (that one wins per key)."""
    if PROJECTS:
        return PROJECTS.search_config(PROJECTS.current())
    root = COPY.main if COPY else root	# a working copy uses the project's settings
    return _load_kit_config(root, os.path.join(root, "session-master-kit"))


def load_config(root, cfg_file=None):
    """Load the `code_search` settings from CFG_FILE, or from the project configuration when no file is given; sets CFG and ROOT."""
    global CFG, ROOT
    ROOT = root
    CFG = {}
    if not cfg_file:
        CFG = project_config(root).get("code_search", {})
        data_module().configure(READERS, data_cfg(), CFG.get("readers", []))
        return
    try:
        with open(cfg_file, encoding="utf-8") as f:
            d = json.load(f)
        CFG = d.get("code_search", d)
        data_module().configure(READERS, data_cfg(), CFG.get("readers", []))
    except Exception:
        raise KitError(f"cannot read config {cfg_file}", code=2)


_BUILD = None  # T1431: the new database while the index of a moved project is rebuilt


def db_path(project=None):
    """Path of the code index database ($CODE_SEARCH_DB, the configured `db`, else code.sqlite in the shared index folder); creates its folder.

    In copy mode the copy's own index, unless PROJECT asks for the project's index."""
    if _BUILD and project is None:
        return _BUILD
    if COPY and project is None:
        return COPY.db("code")
    project = project or ROOT
    key = PROJECTS.current() if PROJECTS else "home"
    rag = PROJECTS.rag if PROJECTS else rag_dir(os.path.abspath(project))
    p = paths.indexes(project, {"code_search": CFG}, rag, PROJECTS, key)["code"]
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    return p


def connect(create=True, timeout=30, force=False):
    """Open the index database (WAL mode) and create its tables on first use."""
    if not CFG and ROOT == ".":
        load_config(find_project())
    c = sqlite3.connect(db_path(), timeout=timeout)
    try:
        try:
            meta = {} if force else dict(c.execute("select k, v from meta"))
        except sqlite3.OperationalError:  # a new file: no table yet
            meta = {}
        if foreign_index(meta) or not force and moved.owner_problem(c, "code"):  # nothing written: WAL mode and the tables would change the other program's file
            return c    # the index run refuses it
        # 9.4.0: one index shared by the master and all agents: WAL lets searches read while another agent re-indexes
        if not c.execute("select 1 from sqlite_master").fetchone():
            moved.mark(c, "code")
        c.execute("pragma journal_mode=wal")
        c.executescript(moved.SCHEMA["code"])
        c.executescript(data_module().SOURCE_SCHEMA)
    except BaseException:
        c.close()	# an open handle stops Windows from moving a damaged file aside
        raise
    return c


def words(s):
    """Split a camelCase or snake_case identifier into lower-case words."""
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", s)
    return s.lower().replace("_", " ")


def module_of(rel):
    """Module of a relative path: its first folder, or an empty string at the top level."""
    rel = COPY.lead + rel if COPY else rel
    return rel.split("/", 1)[0] if "/" in rel else ""


def history_excludes():
    """The pattern of the project's own copy of its ledger history: never a source, whatever the configuration selects."""
    from smk import project as smk_project
    pattern = smk_project.folders.list_excludes(PROJECTS.current() if PROJECTS else "home", smk_project.make(KIT_DIR), lists=False)
    return [re.compile(pattern)] if pattern else []


def find_files(root, stats=None):
    """Discover each path once, with all of the parsers requested for it."""
    m = data_module()
    dirs = {d.lower() for d in CFG.get("exclude_dirs", DEFAULT_EXCLUDE_DIRS)} | {".git", ".hg", ".svn", folders.TEMP} | ({".state"} if COPY else set())
    excludes = m.source_excludes(CFG) + history_excludes()
    excludes += ignored.excludes(COPY.main if COPY else root)	# walk_sources asks with paths of the project
    selection = m.source_selection(CFG)
    roots = CFG.get("roots", ["."])
    data = CFG.get("data_files") or {}
    lead, rebase = (COPY.lead, COPY.rebase) if COPY else ("", list)
    dc = data_cfg()
    dsel = dinc = dexc = dcrefs = None
    if data.get("ref_regex"):
        dinc = m.compile_patterns(data, "include_regex", "code_search.data_files")
        dexc = m.compile_patterns(data, "exclude_regex", "code_search.data_files")
        dcrefs = m.compile_patterns(data, "ref_regex", "code_search.data_files")
        if len(dcrefs) != 1 or not dcrefs[0].groups:
            raise m.SearchConfigError("code_search.data_files.ref_regex must have a capture group")
        dsel = {ext.lower() for ext in (data.get("extensions") or READERS.REFERENCE_EXTENSIONS)}
    einc = m.compile_patterns(dc, "include_regex", "code_search.data_entries") if dc else []
    eexc = m.compile_patterns(dc, "exclude_regex", "code_search.data_entries") if dc else []
    files = {path: "code" for path in m.walk_sources(root, rebase(roots), selection, dirs, excludes, lead, stats)}
    if dsel is not None:
        for path in m.walk_sources(root, rebase(data.get("roots", roots)), (dsel, (), dinc), dirs, excludes + dexc, lead, stats):
            files[path] = files[path] + "+data" if path in files else "data"
    if dc:
        for path in m.walk_sources(root, rebase(dc["roots"] or roots), (set(dc["extensions"]), (), einc), dirs, excludes + eexc, lead, stats):
            if m.wanted_name(path, dc):
                files[path] = files[path] + "+dent" if path in files else "dent"
    return files.items()


def drop(c, rel):
    """Delete the symbols, classes, references and index rows of the file REL."""
    ids = [r[0] for r in c.execute("select id from sym where path=?", (rel,))]
    c.executemany("delete from fts where rowid=?", [(i,) for i in ids])
    c.execute("delete from cls where path=?", (rel,))
    c.execute("delete from ref where path=?", (rel,))
    c.execute("delete from sym where path=?", (rel,))
    c.execute("delete from dfts where rowid in (select id from dent where path=?)", (rel,))
    c.execute("delete from dent where path=?", (rel,))
    data_module().drop_source_lines(c, rel)
    file_words.drop(c, rel)


def store_file(c, rel, result):
    """Map file-local definition numbers to SQLite ids and write the graph."""
    mod = module_of(rel)
    ids = {}
    for key, s in enumerate(result.definitions):
        cur = c.execute("insert into sym(path,module,line,kind,name,owner,sig,doc) values(?,?,?,?,?,?,?,?)",
                        (rel, mod, s.line, s.kind, s.name, s.owner, s.signature, s.doc))
        ids[key] = cur.lastrowid
        if s.owner in CFG.get("skip_fts_owners", []) and s.kind == "field":
            continue  # e.g. thousands of string constants would swamp every free-text query; `def NAME` still finds them
        if s.doc_only:
            continue
        c.execute("insert into fts(rowid,name,owner,sig,doc) values(?,?,?,?,?)",
                  (cur.lastrowid, s.name.lower() + " " + words(s.name), words(s.owner) + " " + s.owner.lower(),
                   words(s.signature), s.doc))
    c.executemany("insert into cls values(?,?,?,?,?)",
                  ((ids[h.key], result.definitions[h.key].name, rel, h.parent, ",".join(h.interfaces))
                   for h in result.hierarchy))
    sites = READERS.base.pack_sites(result.sites)
    c.executemany("insert into ref(kind,name,caller,path,line,sites) values(?,?,?,?,?,?)",
                  ((r.kind, r.name, ids.get(r.caller), rel, r.line, sites.pop(READERS.base.site_key(r), None)) for r in result.references))
    return len(result.definitions)


def _like(text):
    """TEXT as a literal part of a LIKE pattern (with `escape '\\'`)."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def store_data(c, rel, src):
    """Store the references found in a data file by the configured `ref_regex`; returns their count."""
    pattern = CFG.get("data_files", {}).get("ref_regex", "")
    rx = re.compile(pattern[0] if isinstance(pattern, list) else pattern)  # one pattern may be written as a list
    n, line, last = 0, 1, 0
    for m in rx.finditer(src):
        at = m.start()
        # LF, CR LF and CR alone end a line; counted from the match before, not from the start of the file
        line += src.count("\n", last, at) + src.count("\r", last, at) - src.count("\r\n", last, at)
        line -= last > 0 and src[last - 1:last + 1] == "\r\n" and at > last
        last = at
        c.execute("insert into ref(kind,name,path,line) values('xml',?,?,?)", (m.group(1), rel, line))
        n += 1
    return n


def store_entries(c, rel, entries):
    """Map structured reader records to the data and full-text tables."""
    m = data_module()
    mod = module_of(rel)
    n = 0
    for e in entries:
        cur = c.execute("insert into dent(path,module,line,dkind,ctype,name,owner,sig) values(?,?,?,?,?,?,?,?)",
                        (rel, mod, e.line, e.format, e.kind, e.name, e.owner, e.signature))
        c.execute("insert into dfts(rowid,name,owner,sig,text) values(?,?,?,?,?)",
                  (cur.lastrowid, e.name.lower() + " " + m.words_of(e.name), m.words_of(e.owner) + " " + e.owner.lower(),
                   m.words_of(e.signature), e.text))
        n += 1
    return n


def index_signature():
    """Signature of the index schema and the loaded configuration; a change of it forces a full re-read on the next `index`."""
    return json.dumps(CFG, sort_keys=True) + "|" + str(SCHEMA)


def stored_config(signature):
    """Split a stored `json|version` settings signature into (settings, version); returns (None, None) when it is malformed."""
    try:
        value, version = (signature or "").rsplit("|", 1)
        return json.loads(value), int(version)
    except (ValueError, TypeError):
        return None, None


def foreign_index(meta):
    """Why the index META was written by another program (None when it is this kit's own or empty): a `schema` key, a settings
    signature without the kit's `|version` end, a newer schema, or a parser hash of another length than SHA-256."""
    if "schema" in meta:
        return f"it has a 'schema' entry ({meta['schema']}) that this kit never writes"
    if meta.get("config"):
        version = meta["config"].rsplit("|", 1)[-1] if "|" in meta["config"] else ""
        if not version.isdigit():
            return "its settings signature is not in this kit's format"
        if int(version) > SCHEMA:
            return f"it has schema {version}, newer than this kit's {SCHEMA}"
    psig = meta.get("parser_sig") or ""
    if re.fullmatch(r"[0-9a-f]+", psig) and len(psig) != 64:
        return "its parser signature is not this kit's (another hash)"
    return None


def content_settings(settings):
    """Return the settings without the path-membership keys, so a change to those alone keeps the indexed content rows."""
    # These two filters only change path membership. Keep rows for files that still match.
    return {key: value for key, value in settings.items() if key not in PATTERN_KEYS}


def cmd_index(a, quiet=False, paths=None, timeout=30):
    """Index changed files, optionally restricted to PATHS. Only a full scan advances last_index."""
    root = COPY.folder if COPY else os.path.abspath(a.root or main_repo(find_project()))	# 9.4.0: a worktree agent refreshes the shared main index
    if COPY and not a.config:
        a.config = _copy_config_file()
    if PROJECTS and not COPY and os.path.normcase(os.path.realpath(root)) != os.path.normcase(find_project()):	# the registry folder is lower case on Windows
        raise KitError("index root must match the selected project")
    force_root = getattr(a, "force_root", False)
    if not force_root and _registry().is_home_or_parent(root):
        raise KitError(f"refused: {root} is the home directory or one of its ancestors. Pass --force-root to index it.", code=2)
    moved.require_readable(root)  # T1431
    load_config(root, a.config)
    if paths is None and not force_root and _rebuild_moved(lambda: cmd_index(a, quiet, None, timeout)):  # T1431
        return
    from contextlib import closing
    m = data_module()
    limit = m.source_limit(CFG)
    with closing(connect(timeout=timeout, force=force_root)) as c:
        return _index_files(c, a, root, force_root, quiet, paths, limit)


def _index_files(c, a, root, force_root, quiet, paths, limit):
    """Apply a full or partial update in one write transaction."""
    c.execute("begin immediate")
    # 9.4.0: the shared index belongs to one root; indexing another folder into it would drop every file of the project (a test
    # with a temp repo once replaced a whole project index this way)
    other = None if force_root else moved.owner_problem(c, "code")
    if other:
        raise KitError(f"refused: {db_path()} is not this kit's index ({other}). Set SESSION_MASTER_RAG_DIR (or CODE_SEARCH_DB) "
              f"for a separate index, or pass --force-root to replace it.", code=2)
    had = c.execute("select v from meta where k='root'").fetchone()
    root = os.path.realpath(root)
    same_root = had and os.path.normcase(os.path.realpath(had[0])) == os.path.normcase(root)
    if had and not same_root and not force_root:
        raise KitError(f"refused: the shared index {db_path()} belongs to {had[0]}, not {root}. Index that project, set SESSION_MASTER_RAG_DIR "
              f"(or CODE_SEARCH_DB) for a separate index, or pass --force-root to replace it.", code=2)
    # 15.0.0: another program's index in the same file (an own fork of this tool) was once replaced by a kit run
    foreign = foreign_index(dict(c.execute("select k, v from meta")))
    if foreign and not force_root:
        raise KitError(f"refused: {db_path()} is not this kit's index ({foreign}). Set SESSION_MASTER_RAG_DIR (or CODE_SEARCH_DB) "
              f"for a separate index, or pass --force-root to replace it.", code=2)
    if foreign:
        c.execute("delete from meta where k='schema'")
    moved.mark(c, "code")
    stats = {}
    files = find_files(root, stats)  # Validate patterns even if the index is empty or the scan is partial.
    t0 = time.time()
    sig = index_signature()
    old = (c.execute("select v from meta where k='config'").fetchone() or (None,))[0]
    old_cfg, version = stored_config(old)
    psig = parser_sig()
    parser_changed = (c.execute("select v from meta where k='parser_sig'").fetchone() or [None])[0] != psig
    if paths is not None and (foreign or not same_root or old != sig or parser_changed):
        raise ValueError("full scan required after a root, configuration or parser change")
    catalog.ensure_file_stamps(c)
    rebuild = foreign or not same_root or version != SCHEMA or parser_changed or content_settings(old_cfg) != content_settings(CFG)
    if rebuild:
        for t in ("files", "sym", "cls", "ref", "fts", "dent", "dfts", "source_span", "source_fts", "file_words"):
            c.execute("delete from " + t)
    c.execute("insert or replace into meta values('root', ?)", (root,))
    c.execute("insert or replace into meta values('config', ?)", (sig,))
    if paths is None:
        c.execute("insert or replace into meta values('config_file', ?)", (os.path.abspath(a.config) if a.config else "",))
    known = {path: (stamp, kind) for path, stamp, kind in c.execute("select path, stamp, kind from files")}
    known_all = set(known)
    files = list(files)
    if paths is not None:
        files = [(f, kind) for f, kind in files if f in paths]
        known_all.intersection_update(paths)
    snapshot = catalog.Snapshot(c, getattr(a, "quick", False), rebuild)
    fresh = {rel for rel, kind in files if snapshot.unchanged(rel, stats.get(rel), kind, known.get(rel, (None,))[0])}
    dc = data_cfg()
    nf = ns = 0
    reused = 0
    cur = set()
    m = data_module()
    skipped = 0
    # a full scan of a filled index reads and hashes every file: a pool does that part, the loop below only reads the files that changed
    pooled = scan_pool.scan([os.path.join(root, rel) for rel, _ in files if rel not in fresh], limit) if paths is None and known else {}
    for rel, kind in files:
        if rel in fresh:  # not opened: as recorded at its last read (without a row: too large or binary then)
            if rel in known:
                cur.add(rel)
                reused += 1
            continue
        path, found = os.path.join(root, rel), kind
        state, pooled_stamp = pooled.get(path, (None, None))
        if state == scan_pool.GONE or state == scan_pool.SKIP:
            if state == scan_pool.SKIP:
                snapshot.record(rel, stats.get(rel), found, None)
            continue
        if state == scan_pool.BIG:
            snapshot.record(rel, stats.get(rel), found, None)
            skipped += 1
            continue
        if state == scan_pool.OK:
            old_file = known.get(rel)
            if old_file and old_file[0] == pooled_stamp and old_file[1].replace("dentbad", "dent").replace("dentbig", "dent") == kind:
                snapshot.record(rel, stats.get(rel), found, pooled_stamp)
                cur.add(rel)
                reused += 1
                continue
        try:
            stat = os.stat(path)
        except OSError:
            continue
        if stat.st_size > limit:
            snapshot.record(rel, stats.get(rel), found, None)
            skipped += 1
            continue
        try:
            with open(path, "rb") as fh:
                raw = fh.read(limit + 1)
        except OSError:
            continue
        if len(raw) > limit or b"\0" in raw:
            snapshot.record(rel, stats.get(rel), found, None)
            continue
        cur.add(rel)
        stamp = catalog.file_stamp(stat, raw)
        old_file = known.get(rel)
        if old_file and catalog.same_content(old_file[0], stamp, bool(COPY)) and old_file[1].replace("dentbad", "dent").replace("dentbig", "dent") == kind:
            snapshot.record(rel, stats.get(rel), found, old_file[0])
            reused += 1
            continue
        drop(c, rel)
        src = m.decode_source(raw, rel)
        reader = m.registry.source(rel)
        source = READERS.Source(rel, src, raw)
        if "code" in kind and reader.ROLE == "code":
            try:
                result = reader.parse(source)
            except Exception as error:
                print("parse error", rel, error, file=sys.stderr)
                stamp = ""  # matches no content: the next run reads the file again
            else:
                ns += store_file(c, rel, result)
        if "data" in kind:
            ns += store_data(c, rel, src)
        if reader.INDEX_LINES:
            m.store_source_lines(c, rel, src)
        if "dent" in kind:
            if len(raw) > dc["max_bytes"]:
                kind = kind.replace("dent", "dentbig")
            else:
                try:
                    result = m.registry.entries(rel).parse(source, READERS.Options(dc["sig_cap"]))
                except Exception:
                    kind = kind.replace("dent", "dentbad")
                else:
                    ns += store_entries(c, rel, result.data)
        c.execute("insert or replace into files values(?,?,?,?)", (rel, stat.st_mtime, kind, stamp))
        if stamp:
            file_words.record(c, rel, stamp, src, getattr(reader, "SYNTAX", None))
            snapshot.record(rel, stats.get(rel), found, stamp)
        nf += 1
    removed = known_all - cur
    for rel in removed:
        drop(c, rel)
        c.execute("delete from files where path=?", (rel,))
    c.execute("insert or replace into meta values('parser_sig', ?)", (psig,))
    if paths is None:
        c.execute("insert or replace into meta values('last_index', ?)", (str(time.time()),))
    a.index_metrics = {"reused": reused, "changed": nf, "removed": len(removed)}
    catalog.update(c, root, PROJECTS.current() if PROJECTS else "home", catalog.settings(CFG, False),
                   paths, a.index_metrics, snapshot, COPY)
    snapshot.finish(paths is None)
    c.commit()
    tot = c.execute("select count(*) from sym").fetchone()[0]
    if quiet:
        return
    if dc:
        kinds = [r[0] for r in c.execute("select kind from files")]
        print(f"data {c.execute('select count(*) from dent').fetchone()[0]} entries from {sum('dent' in k for k in kinds)} files, "
              f"{sum('dentbig' in k for k in kinds)} skipped (> {dc['max_bytes']} bytes), {sum('dentbad' in k for k in kinds)} unparsable")
    if skipped:
        print(f"{skipped} source files skipped (> {limit} bytes)")
    print(f"indexed {nf}/{len(cur)} files changed, +{ns} symbols/refs, total {tot} symbols, {PC.format_seconds(time.time()-t0)}, db {os.path.getsize(db_path())//1024//1024} MB")


def fts_query(q):
    """Turn a question into an OR query of its words and camelCase identifiers (stop words dropped)."""
    terms = []
    for w in re.findall(r"[A-Za-z0-9]+", q):
        for p in words(w).split():
            p = p.lower()
            if p not in STOP and len(p) > 1 and p not in terms:
                terms.append(p)
        lw = w.lower()
        if lw not in STOP and len(lw) > 3 and lw not in terms and re.search(r"[a-z][A-Z]", w):
            terms.append(lw)
    return " OR ".join('"%s"' % t for t in terms)


def fmt(r):
    """One output line of a symbol row: location, kind, owner.name, signature and first doc sentence."""
    owner = (r["owner"] + ".") if r["owner"] else ""
    return f"{r['path']}:{r['line']}  {r['kind'][0]} {owner}{r['name']}  {r['sig'][:110]}" + (f"  // {r['doc'][:90]}" if r["doc"] else "")


def rows(c, sql, args=()):
    """Run SQL and return the result rows as dicts."""
    cur = c.execute(sql, args)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def fmt_data(r):
    """One output line of a data entry: location, kind/ctype, signature."""
    return f"{r['path']}:{r['line']}  {r['dkind']}/{r['ctype']}  {r['sig'][:130]}"


def data_q(c, text, k):
    """Data entries matching the words of TEXT (all words first, any word when fewer than K): rows of `dent`, best first."""
    fq = fts_query(text)
    out = []
    for fqq in (fq.replace(" OR ", " AND "), fq):
        if not fqq or len(out) >= k:
            continue
        seen = {r["id"] for r in out}  # the all-words hits stay first
        out = out + [r for r in rows(c, "select d.*, bm25(dfts, 10.0, 3.0, 2.0, 1.0) sc from dfts join dent d on d.id=dfts.rowid where dfts match ? "
                     "order by sc limit ?", (fqq, k)) if r["id"] not in seen][:k - len(out)]
    return out


def cmd_q(a, c=None):
    """Print the symbols best matching the words of a.text (BM25), then matching data entries
    (`--code` / `--data` restrict to one kind); return the count."""
    c = c or ready(a)
    fq = fts_query(a.text)
    if not fq:
        print("no terms")
        return 0
    only_data, only_code = getattr(a, "data", False), getattr(a, "code", False)
    ds = [] if only_code else data_q(c, a.text, a.k if only_data else min(a.k, 6))
    if only_data:
        if not ds:
            print("no match (run `index`?)")
        for r in ds:
            print(fmt_data(r))
        return len(ds)
    rs = rows(c, "select s.*, bm25(fts, 8.0, 3.0, 1.0, 2.0) sc from fts join sym s on s.id=fts.rowid where fts match ? "
                 "order by sc + case s.kind when 'class' then -2 when 'field' then 1 else 0 end limit ?", (fq, a.k))
    lines = data_module().search_source_lines(c, a.text, a.k - len(rs))
    if not rs and not ds and not lines:
        print("no match (run `index`?)")
    for r in rs:
        print(fmt(r))
    if ds:
        print(f"-- data ({len(ds)}; --data for data only, --code for code only) --")
        for r in ds:
            print(fmt_data(r))
    for path, line, text in lines:
        print(f"{path}:{line}  line  {text.strip()[:160]}")
    return len(rs) + len(ds) + len(lines)


def split_name(n):
    """Split `Owner.name` into (owner, name); a plain name gives (None, name)."""
    return n.split(".", 1) if "." in n else (None, n)


def data_definitions(c, name, n):
    """Data entries named NAME or `owner.NAME`, ignoring ASCII case. A match makes lower(name) equal to NAME or to a part of NAME
    after one of its dots, so the extra IN term lets dent_lname find the rows instead of a scan of every entry."""
    parts = [name] + [name[i + 1:] for i, ch in enumerate(name) if ch == "."]
    sql = ("select * from dent where lower(name) in (" + ",".join("lower(?)" for _ in parts) + ") and "
           "(lower(name)=lower(?) or lower(owner || '.' || name)=lower(?)) order by path, line, id limit ?")
    return rows(c, sql, (*parts, name, name, n))


def cmd_def(a, c=None):
    """`def NAME`: print where a class, method or field is defined."""
    c = c or ready(a)
    ow, nm = split_name(a.name)
    only_data, only_code = getattr(a, "data", False), getattr(a, "code", False)
    rs = []
    if not only_data:
        sql = "select * from sym where name=?" + (" and owner=?" if ow else "") + " order by (kind='class') desc, path limit ?"
        rs = rows(c, sql, (nm, ow, a.n) if ow else (nm, a.n))
        if not rs and not ow:
            rs = rows(c, "select * from sym where lower(name)=lower(?) limit ?", (nm, a.n))
    if ow and not only_data and not rs:
        rs = rows(c, "select * from sym where name=? order by path, line limit ?", (a.name, a.n))
    ds = [] if only_code else data_definitions(c, a.name, a.n if only_data or not rs else min(a.n, 8))
    for r in rs:
        print(fmt(r))
    if ds:
        if rs:
            print(f"-- data ({len(ds)}) --")
        for r in ds:
            print(fmt_data(r))
    if not rs and not ds:
        print("no definition")
    return len(rs) + len(ds)


def cmd_outline(a, c=None):
    """`outline CLASS [REGEX]`: print the members of a class (line and signature), optionally filtered by a regex."""
    c = c or ready(a)
    limit = getattr(a, "limit", None)
    if ("/" in a.cls or data_module().registry.reader_for(a.cls)
            or c.execute("select 1 from files where path=? or substr(path, -length(?) - 1)='/' || ? limit 1",
                         (a.cls, a.cls, a.cls)).fetchone()):
        p = a.cls[2:] if a.cls.startswith("./") else a.cls  # a file: its entries or symbols with their lines
        # Match the few file paths first; the rows then come from the path index instead of a scan of every row
        by_path = "path in (select path from files where path=? or path like ? escape '\\')"
        ds = rows(c, "select * from dent where " + by_path + " order by path, line, id", (p, "%/" + _like(p)))
        if ds:
            rx = re.compile(a.regex, re.I) if a.regex else None
            shown = [r for r in ds if rx is None or rx.search(r["name"] + " " + r["sig"])][:limit or 400]
            many = len({r["path"] for r in ds}) > 1
            for r in shown:
                print(f"{r['line']:>5}: {r['ctype']}  {r['sig'][:130]}" + (f"   [{r['path']}]" if many else ""))
            return len(shown)
        ss = rows(c, "select * from sym where " + by_path + " order by line, id", (p, "%/" + _like(p)))
        if ss:  # a source file: its symbols
            rx = re.compile(a.regex, re.I) if a.regex else None
            shown = [r for r in ss if rx is None or rx.search(r["name"] + " " + r["sig"])][:limit or 400]
            many = len({r["path"] for r in ss}) > 1
            for r in shown:
                print(f"{r['line']:>5}: {r['sig'][:130]}" + (f"   [{r['path']}]" if many else ""))
            return len(shown)
    cl = rows(c, "select * from sym where kind='class' and name=?", (a.cls,))
    if not cl:
        print("no such class")
        return 0
    result_count = 0
    for k in cl[:3]:
        if result_count == limit:
            break
        print(f"== {k['path']}:{k['line']}  {k['sig']}")
        result_count += 1
        rs = rows(c, "select * from sym where path=? and owner=? order by line", (k["path"], a.cls))
        rx = re.compile(a.regex, re.I) if a.regex else None
        for r in rs:
            if result_count == limit:
                break
            line = f"{r['line']:>5}: {r['sig'][:130]}"
            if r["kind"] == "class" or (rx is None or rx.search(r["name"] + " " + r["sig"])):
                print(line)
                result_count += 1
    return result_count


def definition_hits(c, name):
    """Return (path, line, kind, signature) rows for symbols and data entries matching NAME or `owner.member`, deduplicated by location."""
    owner, separator, member = name.rpartition(".")
    hits = c.execute(
        "select path,line,kind,sig from sym where name=? or (name=? and owner=?) "
        "order by (kind='class') desc,path,line,id",
        (name, member if separator else name, owner),
    ).fetchall()
    hits += c.execute(
        "select path,line,dkind,sig from dent where lower(name)=lower(?) "
        "or (lower(name)=lower(?) and lower(owner)=lower(?)) order by path,line,id",
        (name, member if separator else name, owner),
    ).fetchall()
    return list({(hit[0], hit[1]): hit for hit in reversed(hits)}.values())[::-1]


def source_root(c):
    """Return the real path of the indexed source root stored in the index, or None when none is recorded."""
    record = c.execute("select v from meta where k='root'").fetchone()
    return os.path.realpath(record[0]) if record else None


def cmd_show(a, c=None):
    """Show a definition's source, or enumerate the matches for --pick."""
    c = c or ready(a)
    root = source_root(c)
    hits = definition_hits(c, a.name)
    if not hits:
        hits = data_module().line_hits(c, a.name)
    if not hits:
        name = a.name[2:] if a.name.startswith("./") else a.name
        hits = [(path, 1, "file", "file") for path, in c.execute(
            "select path from files where path=? or substr(path, -length(?) - 1)='/' || ? order by (path=?) desc,path",
            (name, name, name, name))]
    if not hits or root is None:
        print("no definition or indexed file")
        return 0
    if a.pick is None and len(hits) > 1:
        print("Several matches. Select one with --pick N.")
        options = hits[:getattr(a, "choice_limit", None)]
        for i, (path, line, kind, signature) in enumerate(options, 1):
            print(f"{i}. {path}:{line}  {kind}  {signature}")
        if len(options) < len(hits):
            print(f"... {len(hits) - len(options)} more")
        return len(options)
    pick = (a.pick or 1) - 1
    if pick >= len(hits):
        print(f"pick must be 1-{len(hits)}")
        return 0
    return data_module().show_source(root, hits[pick], a.lines, data_module().source_limit(CFG))


def cmd_refs(a, c=None):
    """Group each indexed source location that refers to the requested name."""
    c = c or ready(a)
    root = source_root(c)
    if root is None:
        print("no indexed files")
        return 0
    names = a.name if isinstance(a.name, list) else [a.name]
    wanted = []
    for name in names:
        positions = {}
        for path, line, _, _ in definition_hits(c, name):
            positions.setdefault(path, {}).setdefault(line, set()).add("defined")
        wanted.append((name, positions))
    paths = file_words.candidates(c, root, names, set().union(*(positions for _, positions in wanted)))
    limit = data_module().source_limit(CFG)
    texts = {}
    results = data_module().find_source_refs(root, paths, wanted, limit, texts=texts)   # one pass for all names
    holder = places.Enclosing(c, root, limit, texts)

    def place(path, line, text):
        """One output line: location and enclosing method, the source line with --source."""
        name = holder(path, line)
        return f"{path}:{line}" + (f"  {name}" if name else "") + (f"  | {text.strip()[:240]}" if getattr(a, "source", False) else "")
    total = 0
    for name, groups in zip(names, results):
        if len(names) > 1:
            print(f"== {name} ==")
        total += data_module().print_source_refs(groups, a.n, place)
    return total


def cmd_local(a, c):
    """Search an allowlisted adapter in the current code index."""
    return catalog.search(a, c, ROOT, PROJECTS.current() if PROJECTS else "home", catalog.settings(CFG, False))


def cmd_writers(a, c):
    """Report lexical Java writes with enclosing symbol and bounded source excerpts."""
    name = a.query.rsplit(".", 1)[-1]
    where = "where r.name=? and " + ("r.kind='write'" if a.no_init else "r.kind in ('write','init')")
    total = c.execute("select count(*) from ref r " + where, (name,)).fetchone()[0]
    print(f"{total} assignment{'s' if total != 1 else ''} of {name} (by name, receiver type unresolved)")
    root = source_root(c)
    previous = None
    for path, line, kind, owner, symbol in c.execute(
            "select r.path,r.line,r.kind,s.owner,s.name from ref r left join sym s on s.id=r.caller "
            + where + " order by r.path,r.line,r.rowid limit ?", (name, a.n)):
        if path != previous:
            source = data_module().read_source(root, path, data_module().source_limit(CFG)) if root else None
            lines = READERS.base.split_lines(source) if source else []
            previous = path
        excerpt = lines[line - 1].strip()[:120] if 0 < line <= len(lines) else ""
        who = ".".join(x for x in (owner, symbol) if x) or "-"
        print(f"{path}:{line}  in {who}" + ("  (init)" if kind == "init" else "") + ("   | " + excerpt if excerpt else ""))
    if total > a.n:
        print(f"... {total-a.n} more")
    return total


def positive_number(value):
    """Parse VALUE as an integer for argparse; raises ArgumentTypeError when it is below 1."""
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return n


def several(command, attr):
    """Run COMMAND once for each name in the argument ATTR; with more than one name each group has a `== name ==` line."""
    def run(a, c=None):
        value = getattr(a, attr)
        names = value if isinstance(value, list) else [value]
        c = c or ready(a)
        total = 0
        for name in names:
            if len(names) > 1:
                print(f"== {name} ==")
            one = argparse.Namespace(**vars(a))
            setattr(one, attr, name)
            total += command(one, c)
        return total
    return run


def add_source_commands(parsers):
    """Register the `show` and `refs` subcommands on the given subparsers."""
    p = parsers.add_parser("show", help="display source at a definition")
    p.add_argument("name")
    p.add_argument("--pick", type=positive_number, help="select the numbered match")
    p.add_argument("--lines", "-n", type=positive_number, default=120, help="maximum source lines (default 120)")
    p.set_defaults(f=cmd_show)
    p = parsers.add_parser("refs", help="group references across the indexed files")
    p.add_argument("name", nargs="+")
    p.add_argument("-n", type=positive_number, help="maximum results per group")
    p.add_argument("--source", "-s", action="store_true", help="add the source line to each place")
    p.set_defaults(f=cmd_refs)


def cmd_callers(a, c=None):
    """`callers NAME`: print the methods that call NAME (by name) with the file and line of the call."""
    return calls.callers(a, c or ready(a))


def cmd_callees(a, c=None):
    """`callees SYMBOL`: print the names called from a method or class."""
    return calls.callees(a, c or ready(a))


def cmd_uses(a, c=None):
    """`uses TYPE`: print the `TYPE.TYPE`, `new TYPE(` and `TYPE.member` uses and the data-file references naming TYPE."""
    c = c or ready(a)
    rs = rows(c, "select r.line cl, r.path, r.kind rk, s.owner, s.name from ref r left join sym s on s.id=r.caller "
                 "where r.name=? and r.kind in ('type','new','qual') order by r.kind, r.path, r.line", (a.type,))
    out = [f"{r['path']}:{r['cl']}  {r['rk'] if r['rk']!='type' else 'TYPE'} in " + (f"{r['owner']}.{r['name']}" if r["owner"] else (r["name"] or "-")) for r in rs]
    xs = rows(c, "select path, count(*) n, min(line) l from ref where kind='xml' and name=? group by path order by path", (a.type,))
    root, fields, what = source_root(c), None, "the field"
    if root:
        limit = data_module().source_limit(CFG)
        fields = places.field_uses(c, root, a.type, limit)
        if fields is None and not rs and not xs and not rows(c, "select 1 from sym where kind='class' and name=?", (a.type,)):
            fields, what = places.name_uses(c, root, a.type, "", set(), limit) or None, "the word"  # e.g. an enum constant
    if fields is not None:
        holder = places.Enclosing(c, root, limit)
        print(f"{len(fields)} uses of {what} {a.type} (by name)")
        for path, line in fields[:a.n]:
            name = holder(path, line)
            print(f"{path}:{line}" + (f"  {name}" if name else ""))
        if len(fields) > a.n:
            print(f"... {len(fields) - a.n} more (raise -n)")
        if not rs and not xs:
            return len(fields)
    print(f"{len(rs)} Java uses, {len(xs)} XML files with attribute {a.type}")
    limited(out, a.n)
    limited([f"{x['path']}:{x['l']}  xml x{x['n']}" for x in xs], a.n)
    return len(rs) + len(xs) + len(fields or ())


def cmd_hier(a, c=None):
    """`hier CLASS`: print the superclass chain, the interfaces and the direct subclasses and implementors."""
    c = c or ready(a)
    cl = rows(c, "select * from cls where name=?", (a.cls,))
    below = "select name, path from cls where super=? or (',' || ifaces || ',') like ? escape '\\' order by name"
    if not cl:
        sub = rows(c, below, (a.cls, f"%,{_like(a.cls)},%"))
        if not sub:
            print("no such class")
            return 0
        print(f"{a.cls}  (external: from a library, not in the index)")
        limited([f"{s['name']}  {s['path']}" for s in sub], a.n)
        print(f"{len(sub)} direct subclasses/implementors")
        return 1 + len(sub)
    chain, seen = [], set()
    cur = cl[0]
    print(f"{cl[0]['path']}  extends {cl[0]['super'] or '-'}  implements {cl[0]['ifaces'] or '-'}")
    nm = cur["super"]
    while nm and nm not in seen:
        seen.add(nm)
        r = rows(c, "select * from cls where name=? limit 1", (nm,))
        chain.append(nm + (f" ({r[0]['path']})" if r else " (external)"))
        nm = r[0]["super"] if r else None
    print("super chain: " + " > ".join(chain))
    sub = rows(c, below, (a.cls, f"%,{_like(a.cls)},%"))
    limited([f"{s['name']}  {s['path']}" for s in sub], a.n)
    print(f"{len(sub)} direct subclasses/implementors")
    return 1 + len(sub)


def cmd_stats(a, c=None):
    """`stats`: print the index location and its file, symbol and reference counts."""
    c = c or ready(a)
    print(db_path(), os.path.getsize(db_path()) // 1024 // 1024, "MB",
          c.execute("select count(*) from files").fetchone()[0], "files",
          c.execute("select count(*) from sym").fetchone()[0], "symbols",
          c.execute("select count(*) from ref").fetchone()[0], "refs",
          c.execute("select count(*) from dent").fetchone()[0], "data entries")


def _record_sqlite_metric(op, ms, ok=True, result_count=None, index_metrics=None):
    """Record timing, counts and the agent job only; never persist search text or returned source content.

    Nothing is written when SMK_SEARCH_NO_METRICS is set (the background rounds of index-watch.py)."""
    if os.environ.get("SMK_SEARCH_NO_METRICS"):
        return
    try:
        main = main_repo(find_project())
        sd = project_config(main).get("state_dir")
        st = PROJECTS.state if PROJECTS else _registry().state_dir(main, {"state_dir": sd})
        os.makedirs(st, exist_ok=True)
        mp = os.path.join(st, "sqlite-metrics.jsonl")
        rag = PROJECTS.index(PROJECTS.current()) if PROJECTS else folders.index_folder(main, st)
        rel = paths.metric_name(db_path(), st, "code", rag)
        rec = {"ts": round(time.time(), 3), "db": rel, "tool": "code-search", "op": str(op), "ms": round(float(ms), 3), "ok": bool(ok)}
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


def _copy_config_file():
    """Copy mode: the --config file the project's index was made with (kept in the copy index after seeding), or None."""
    meta = copy_index.main_meta(COPY.db("code")) or copy_index.main_meta(db_path(COPY.main))
    return meta.get("config_file") or None


def _copy_prepare():
    """Copy mode: load the project's settings; on first use seed the copy index from the project's index and index the copy."""
    load_config(COPY.main)	# the project's own settings name its index file
    main_db = db_path(COPY.main)
    cfg_file = _copy_config_file()
    load_config(COPY.folder, cfg_file)
    if copy_index.built(COPY.db("code")):
        return
    locks = PC.state_files()
    with locks.locked(COPY.db("code") + ".seed", 300):	# one first call makes the index, others wait for it
        if not copy_index.built(COPY.db("code")):
            _copy_first(main_db, cfg_file)


def _copy_first(main_db, cfg_file):
    """Take the project's index over into the copy and index what differs."""
    from contextlib import closing
    t0 = time.time()
    with closing(connect()):
        pass
    taken = copy_index.seed(COPY, "code", main_db, COPY.db("code"),
                            lambda meta: meta.get("parser_sig") == parser_sig() and meta.get("config") == index_signature())
    args = argparse.Namespace(root=COPY.folder, config=cfg_file, force_root=False)
    cmd_index(args, quiet=True)
    print(f"copy index {COPY.folder}: {taken} files from the project index, {args.index_metrics['changed']} read, "
          f"{PC.format_seconds(time.time() - t0)}", file=sys.stderr)


def _rebuild_moved(build, refusal=None):
    """T1431: replace the index of a project whose folder changed, by BUILD() into a new database (see moved.rebuild)."""
    if not PROJECTS or COPY or _BUILD:
        return False
    db = db_path()
    if os.environ.get("CODE_SEARCH_DB") and PROJECTS.current() == "home":
        refusal = refusal or "CODE_SEARCH_DB is set"
    if foreign_index(moved.stored(db)):
        refusal = refusal or "not this kit's index"

    def into(new):
        global _BUILD
        _BUILD = new
        try:
            build()
        finally:
            _BUILD = None
    return moved.rebuild(PROJECTS, lambda: _registry().project_registry(KIT_DIR), db, into, refusal)


def ready(a):
    """Open the index for a search, allowing a read-only copy in restricted environments."""
    if COPY:
        _copy_prepare()
    elif not CFG and ROOT == ".":
        load_config(find_project())
    if PROJECTS and getattr(a, "cmd", None) != "stats":  # T1431: never answer from another folder's index
        args = argparse.Namespace(root=PROJECTS.folder(PROJECTS.current()), config=None, force_root=False)
        _rebuild_moved(lambda: cmd_index(args, quiet=True), "--no-index" if getattr(a, "no_index", False) else None)
    from smk.search import index_use
    usage = sys.modules.setdefault("smk_index_use", index_use)
    c = usage.query_connection(db_path(), connect, refresh, a)
    if c is not None and PROJECTS and not COPY and getattr(a, "cmd", None) != "stats":
        moved.pin(PROJECTS, c)  # checked and read in one snapshot: a rebuild after this is not seen
    return c


def refresh(a, c):
    """Apply new path patterns or schema changes, and refresh stale results."""
    meta = dict(c.execute("select k, v from meta"))
    if not meta.get("last_index") or foreign_index(meta):
        return
    root = meta.get("root") or main_repo(find_project())
    if not os.path.isdir(root) or _registry().is_home_or_parent(root):
        return
    cfg_file = meta.get("config_file") or None
    load_config(root, cfg_file)
    old, version = stored_config(meta.get("config"))
    if old is None or content_settings(old) != content_settings(CFG):
        return  # Other existing configuration changes still use the explicit index command.
    if version == SCHEMA and old == CFG and meta.get("parser_sig") == parser_sig() and time.time() - float(meta["last_index"]) <= FRESH_SECONDS:
        return
    args = argparse.Namespace(root=root, config=cfg_file, force_root=False, quick=True)
    cmd_index(args, quiet=True)
    a.index_metrics = args.index_metrics


def add_data_filter(p):
    """Add the mutually exclusive --code (code symbols only) and --data (data entries only) flags to the parser P."""
    g = p.add_mutually_exclusive_group()
    g.add_argument("--code", action="store_true", help="code symbols only")
    g.add_argument("--data", action="store_true", help="data entries only (needs code_search.data_entries)")


def parse_args(argv=None):
    """Resolve the command, arguments and defaults shared by CLI and MCP searches."""
    labels = ", ".join(r.LABEL for r in READERS.iter_readers() if "callers" in r.SUPPORTS)
    ap = argparse.ArgumentParser(description=__doc__ + "\nCallers by name: " + labels, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("index"); p.add_argument("--root"); p.add_argument("--config"); p.add_argument("--force-root", action="store_true"); p.add_argument("--quick", action="store_true", help=argparse.SUPPRESS); p.set_defaults(f=cmd_index)
    p = sp.add_parser("q"); p.add_argument("text"); p.add_argument("-k", type=int, default=12); add_data_filter(p); p.set_defaults(f=cmd_q)
    add_source_commands(sp)
    queries.add(sp, "writers", cmd_writers, 30)
    queries.add(sp, "local", cmd_local, 10)
    p = sp.add_parser("def"); p.add_argument("name", nargs="+"); p.add_argument("-n", type=int, default=15); add_data_filter(p); p.set_defaults(f=several(cmd_def, "name"))
    p = sp.add_parser("outline"); p.add_argument("cls"); p.add_argument("regex", nargs="?"); p.set_defaults(f=cmd_outline)
    p = sp.add_parser("callers"); p.add_argument("name", nargs="+"); p.add_argument("-n", type=int, default=30); p.add_argument("--module"); p.set_defaults(f=several(cmd_callers, "name"))
    p = sp.add_parser("callees"); p.add_argument("sym"); p.add_argument("-n", type=int, default=40); p.set_defaults(f=cmd_callees)
    method_tree.add(sp)
    p = sp.add_parser("uses"); p.add_argument("type", nargs="+"); p.add_argument("-n", type=int, default=30); p.set_defaults(f=several(cmd_uses, "type"))
    p = sp.add_parser("hier"); p.add_argument("cls"); p.add_argument("-n", type=int, default=30); p.set_defaults(f=cmd_hier)
    p = sp.add_parser("stats"); p.set_defaults(f=cmd_stats)
    for name, sub in sp.choices.items():
        if name not in ("index", "stats"):
            sub.add_argument("--no-index", action="store_true", help="skip the automatic quick index before the query")
    return ap.parse_args(argv)


def main(argv=None):
    """Parse ARGV (default: the command line), run the subcommand and record its timing in sqlite-metrics.jsonl."""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # source text may hold characters a cp1252 output cannot encode
    except Exception:
        pass
    a = parse_args(argv)
    t0 = time.perf_counter()
    ok = False
    result_count = None
    try:
        # Search commands return only a count so telemetry measures yield without storing query or result text.
        if a.cmd == "index":
            if COPY:
                _copy_prepare()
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
    except data_module().SearchConfigError as ex:
        raise KitError(str(ex), code=2)
    finally:
        _record_sqlite_metric(a.cmd, (time.perf_counter() - t0) * 1000.0, ok=ok,
                              result_count=result_count, index_metrics=getattr(a, "index_metrics", None))
    if a.cmd in queries.QUERY_OPS["code"] and (result_count or 0) < (0 if a.cmd == "hier" else 1):
        raise KitError(code=1)  # nothing found


if __name__ == "__main__":
    main()

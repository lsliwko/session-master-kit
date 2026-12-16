#!/usr/bin/env python3
"""code-search: local code index (SQLite FTS5 + small call/hierarchy graph, stdlib only, no server, no network unless the optional
helper LLM reranks `q` results: "helper_llm" in the configuration, off by default, see helper_llm.py; keyword order is the fallback).
Part of the session-master kit 9.2.0. Generic: works in any repo; project specifics come from configuration, not code.

Per symbol (class, method, ctor, field, function): file:line, signature, 1-line doc comment. Graph: caller -> callee NAME (no type
resolution: a name match, so common names are noisy), class -> superclass/interfaces, `X.TYPE`-style uses, optional data-file refs.
Languages: Java (brace parser, most exact), Python (indent parser), and a generic line scanner for js ts tsx jsx kt cs go rs c cpp h
hpp swift php rb scala (declarations by keyword; calls by name attributed to the nearest declaration).

  code-search.py index [--root DIR] [--config FILE]   incremental by file mtime
  code-search.py q "text" [-k 12] [--code|--data] [--helper|--no-helper]   symbols matching words (camelCase split, BM25; name > owner > doc)
  code-search.py def NAME [--code|--data]             definitions (`Owner.name` narrows)
  code-search.py outline CLASS|FILE [REGEX]           members of a class (or the entries of a data file): line, signature (instead of reading the file)
  code-search.py callers NAME [-n 30] [--module P]    methods that call NAME (by name), file:line of the call
  code-search.py callees SYMBOL [-n 40]               names called from a method / class (`Owner.method` or `method`)
  code-search.py uses TYPE [-n 30]                    `TYPE.TYPE` / `new TYPE(` / `TYPE.member` uses + data-file refs naming TYPE
  code-search.py hier CLASS                           superclass chain, interfaces, direct subclasses/implementors
  code-search.py stats

Every query subcommand first runs a quiet incremental index when the last one is older than 15 s (same root as the last `index`;
`--no-index` skips it). `index-watch.py` keeps the index fresh in the background (every 10 s); its rounds set
SMK_SEARCH_NO_METRICS=1 so they write no query metrics. A db that was never built, or built with another configuration, is not touched: run `index`.

Root: --root, else $SESSION_MASTER_PROJECT_DIR or a provider alias, else the nearest directory with .git or a project-local provider folder, else the current directory.
Indexing the home directory or one of its ancestors requires --force-root.
Configuration (optional): <project>/session-master-kit/session-master-config.json (or .claude/session-master-config.json) "code_search" (or --config
FILE with the same keys, or the object itself):
  "roots":              ["."]            folders (globs, relative to the root) to scan, e.g. ["services/*/src", "lib"]
  "extensions":         [".java", ".py", ".ts", ...]   file types to index (default: all languages above)
  "exclude_dirs":       ["node_modules", ".git", "build", ...]   directory NAMES never entered (default list: build/vendor/VCS/IDE dirs)
  "exclude_regex":      ["generated/"]   regexes on the relative path (forward slashes); matching files are skipped
  "include_regex":      []               if set, a file must also match one of these
  "skip_fts_owners":    ["Strings"]      field symbols of these classes stay out of `q` (e.g. thousands of constants); `def` still finds them
  "data_files":         {"include_regex": "\\.xml$", "exclude_regex": "", "roots": ["."], "ref_regex": "<[\\w-]*attribute[\\w-]*\\b[^>]*>\\s*([A-Z]\\w*)"}
                        optional: scan non-code files and record every first capture group as a reference (shown by `uses TYPE`)
  "data_entries":      {"extensions": [".xml", ".properties", ".json", ".yaml"], "xml": {"elements": [{"tag": "item", "name_attr": "id"}]}}
                        optional (off unless the key is present): index data files as key/value ENTRIES (`dent` + FTS `dfts`, separate from code
                        symbols): XML (one entry per file + one per configured element), .properties, JSON/JSON5, YAML. `q` and `def`
                        also search them (`--code` code only, `--data` data only), `outline FILE.xml` lists a file's entries. All keys: data_index.py.
  "db":                 "path"           index file (default <state dir>/rag/code.sqlite)
State dir = $SESSION_MASTER_DIR / $CLAUDE_MASTER_DIR / $GEMINI_MASTER_DIR / $CODEX_MASTER_DIR, else config "state_dir", else ~/.cache/claude-master/<project folder name> (the kit's state dir;
$CODE_SEARCH_DB overrides the file).
Run with `python3 -I`.
"""
import argparse, bisect, fnmatch, glob, json, os, re, sqlite3, sys, time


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

KEYWORDS = set("if for while switch catch synchronized return new throw else do try finally assert super this case instanceof sizeof "
               "int long short byte char float double boolean void".split())
STOP = set("a an and are as at be by do does for from how i in is it of on or the to what when where which who why with my we our "
           "you your can should this that there into use using need get".split())
MODS = r"(?:public|protected|private|static|final|abstract|synchronized|native|strictfp|transient|volatile|default|sealed|non-sealed)"
CLASS_RE = re.compile(r"(?:^|[\s)])(class|interface|enum|record|@interface)\s+([A-Za-z_]\w*)")
COMMENT_RE = re.compile(r'"""(?:\\.|[^\\])*?"""|//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'', re.S)
DELIM = re.compile(r"[{};]")
CALL_RE = re.compile(r"(?<![\w$])([A-Za-z_]\w*)\s*\(")
TYPE_RE = re.compile(r"\b([A-Z]\w*)\s*\.\s*TYPE\b")
QUAL_RE = re.compile(r"(?<![\w.$])([A-Z][A-Za-z0-9]+)\s*\.\s*[A-Za-z_]")
NEW_RE = re.compile(r"\bnew\s+([A-Z]\w*)")


FRESH_SECONDS = 15  # queries run a quiet incremental index first when the last index is older than this (--no-index skips)
DEFAULT_EXTS = [".java", ".py", ".js", ".jsx", ".ts", ".tsx", ".kt", ".cs", ".go", ".rs", ".c", ".cpp", ".h", ".hpp", ".swift", ".php", ".rb", ".scala"]
DEFAULT_EXCLUDE_DIRS = [".git", ".hg", ".svn", ".idea", ".vscode", ".gradle", "node_modules", "bower_components", "vendor", "third_party",
                        "build", "dist", "out", "target", "bin", "obj", "__pycache__", ".venv", "venv", "env", ".tox", ".mypy_cache", ".cache",
                        ".next", "coverage", "site-packages"]
CFG = {}
ROOT = "."
_DATA_MODULE = []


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


DEFAULT_EXCLUDE_DIRS += [d for d in _registry().project_dirs() if d not in DEFAULT_EXCLUDE_DIRS]	# the hosts' own project folders (.claude, ...)


PROJECTS = _registry().project_registry(os.path.dirname(os.path.abspath(__file__)))
if PROJECTS and __name__ == "__main__":
    PROJECTS.search_cli(__file__, sys.argv)


def find_project():
    """Return the project root using the shared provider registry."""
    return PROJECTS.folder(PROJECTS.current()) if PROJECTS else _registry().find_project()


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
    """9.4.0: ONE index per project, shared by the master and every agent: $SESSION_MASTER_RAG_DIR (alias $CLAUDE_RAG_DIR), else <state dir>/rag; state dir =
    $SESSION_MASTER_DIR (or a provider's *_MASTER_DIR) or ~/.cache/claude-master/<main checkout folder name> (worktrees resolve to the main checkout)."""
    env = _registry().env_rag_dir()
    if env:
        return env
    main = main_repo(root)
    sd = project_config(main).get("state_dir")	# 10.0.0: config "state_dir"
    st = _registry().state_dir(main, {"state_dir": sd})
    return os.path.join(st, "rag")


def _load_kit_config(project, kit_dir):
    """Return the merged kit configuration (JSON5 allowed; session-master-config.json first) via providers/__init__.py next to this script.

    The providers module is executed once per process and reused."""
    try:
        return _registry().load_config(project, kit_dir)
    except Exception:
        return {}


def data_module():
    """The data_index module next to this script (executed once per process, no bytecode written), or None when it cannot be loaded."""
    import importlib.util
    if not _DATA_MODULE:
        prev = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            spec = _KL.spec("session_master_data_index", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data_index.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _DATA_MODULE.append(mod)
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
    """Short SHA-1 of this script and data_index.py, stored as meta `parser_sig`: a change of either makes the next `index` re-parse every file."""
    import hashlib
    h = hashlib.sha1()
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (os.path.abspath(__file__), os.path.join(here, "data_index.py")):
        try:
            with open(p, "rb") as f:
                h.update(f.read())
        except OSError:
            h.update(b"-")
    return h.hexdigest()[:16]


def project_config(root):
    """10.0.0: <root>/.claude/session-master-config.json, then <root>/session-master-kit/session-master-config.json on top (that one wins per key)."""
    if PROJECTS:
        return PROJECTS.search_config(PROJECTS.current())
    return _load_kit_config(root, os.path.join(root, "session-master-kit"))


def load_config(root, cfg_file=None):
    """Load the `code_search` settings from CFG_FILE, or from the project configuration when no file is given; sets CFG and ROOT."""
    global CFG, ROOT
    ROOT = root
    CFG = {}
    if not cfg_file:
        CFG = project_config(root).get("code_search", {})
        return
    try:
        with open(cfg_file, encoding="utf-8") as f:
            d = json.load(f)
        CFG = d.get("code_search", d)
    except Exception:
        print("cannot read config", cfg_file, file=sys.stderr)
        sys.exit(2)


def db_path():
    """Path of the code index database ($CODE_SEARCH_DB, the configured `db`, else code.sqlite in the shared rag folder); creates its folder."""
    if PROJECTS and PROJECTS.current() != "home":
        p = os.path.join(PROJECTS.index(PROJECTS.current()), "code.sqlite")
    elif os.environ.get("CODE_SEARCH_DB"):
        p = os.environ["CODE_SEARCH_DB"]
    elif CFG.get("db"):
        p = os.path.join(ROOT, CFG["db"])
    else:
        p = os.path.join(rag_dir(os.path.abspath(ROOT)), "code.sqlite")
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    return p


def connect(create=True, timeout=30):
    """Open the index database (WAL mode) and create its tables on first use."""
    if not CFG and ROOT == ".":
        load_config(find_project())
    c = sqlite3.connect(db_path(), timeout=timeout)
    # 9.4.0: one index shared by the master and all agents: WAL lets searches read while another agent re-indexes
    c.execute("pragma journal_mode=wal")
    c.executescript("""
    create table if not exists files(path text primary key, mtime real, kind text);
    create table if not exists sym(id integer primary key, path text, module text, line int, kind text, name text, owner text, sig text, doc text);
    create index if not exists sym_name on sym(name);
    create index if not exists sym_owner on sym(owner);
    create index if not exists sym_path on sym(path);
    create table if not exists cls(sym int, name text, path text, super text, ifaces text);
    create index if not exists cls_name on cls(name);
    create index if not exists cls_super on cls(super);
    create table if not exists ref(kind text, name text, caller int, path text, line int);
    create index if not exists ref_name on ref(name, kind);
    create index if not exists ref_path on ref(path);
    create index if not exists ref_caller on ref(caller);
    create table if not exists meta(k text primary key, v text);
    create virtual table if not exists fts using fts5(name, owner, sig, doc, tokenize='unicode61');
    create table if not exists dent(id integer primary key, path text, module text, line int, dkind text, ctype text, name text, owner text, sig text);
    create index if not exists dent_lname on dent(lower(name));
    create index if not exists dent_path on dent(path);
    create virtual table if not exists dfts using fts5(name, owner, sig, text, tokenize='unicode61');
    """)
    return c


def words(s):
    """Split a camelCase or snake_case identifier into lower-case words."""
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", s)
    return s.lower().replace("_", " ")


def blank(m):
    """Replace every character of a regex match except newlines with a space (keeps offsets and line numbers)."""
    return re.sub(r"[^\n]", " ", m.group(0))


def clean(src):
    """blank out comments and string/char literals (same length, newlines kept); also return comments [(start, end, text)]."""
    cm = []

    def rep(m):
        """Regex replacement callback: record comments, blank their text and the contents of string and char literals."""
        t = m.group(0)
        if t.startswith("/**") or t.startswith("//") or t.startswith("/*"):
            cm.append((m.start(), m.end(), t))
        if t[0] in "\"'":
            return t[0] + re.sub(r"[^\n]", " ", t[1:-1]) + t[-1] if len(t) >= 2 else t
        return re.sub(r"[^\n]", " ", t)
    return COMMENT_RE.sub(rep, src), cm


def doc_text(t):
    """First sentence (at most 200 characters) of a doc comment, without comment markers, tags and HTML."""
    t = re.sub(r"^/\*+|\*+/$", "", t.strip())
    t = re.sub(r"(?m)^\s*(//+|\*+)", "", t)
    t = re.sub(r"\{@\w+\s+([^}]*)\}", r"\1", t)
    t = re.sub(r"<[^>]+>", " ", t)
    lines = [l.strip() for l in t.split("\n")]
    out = []
    for l in lines:
        if l.startswith("@") or not l:
            if out:
                break
            continue
        out.append(l)
        if l.endswith("."):
            break
    return re.sub(r"\s+", " ", " ".join(out))[:200]


def match_braces(text):
    """Map the offset of every `{` to the offset of its matching `}`."""
    st, m = [], {}
    for x in re.finditer(r"[{}]", text):
        if x.group() == "{":
            st.append(x.start())
        elif st:
            m[st.pop()] = x.start()
    return m


def short(t):
    """Squeeze whitespace, drop annotations and cut a signature to 170 characters."""
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"@\w+(\([^)]*\))?\s*", "", t)
    return t[:170]


def simple_types(s):
    """Split a comma-separated type list at the top level (commas inside `<...>` are kept)."""
    out = []
    depth = 0
    cur = ""
    for ch in s:
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
        elif ch == "," and depth == 0:
            out.append(cur)
            cur = ""
        elif depth == 0:
            cur += ch
    out.append(cur)
    return [x.strip().split(".")[-1] for x in out if x.strip()]


def parse_java(src, rel, module):
    """returns (syms, classes, refs). syms: dict(line, kind, name, owner, sig, doc, key); refs: (kind, name, symkey, line)."""
    text, comments = clean(src)
    nl = [m.start() for m in re.finditer("\n", text)]
    cstarts = [c[0] for c in comments]
    match = match_braces(text)

    def line_of(p):
        """1-based line number of the character offset P."""
        return bisect.bisect_left(nl, p) + 1

    def doc_for(start, first_real):
        """Doc comment of the declaration between the statement start and its first real token, or an empty string."""
        i = bisect.bisect_left(cstarts, start)
        best = None
        while i < len(comments) and comments[i][0] < first_real:
            best = comments[i]
            i += 1
        return doc_text(best[2]) if best else ""

    syms, classes, spans = [], [], []  # spans: (start, end, key)
    stack = []  # (name, kind, end_pos, key)
    pos = stmt = 0
    pkg = re.search(r"\bpackage\s+([\w.]+)", text)

    def add(kind, name, owner, sig, doc, p):
        """Append a symbol to the result and return its key."""
        key = len(syms)
        syms.append(dict(line=line_of(p), kind=kind, name=name, owner=owner, sig=sig, doc=doc, key=key))
        return key

    def header_pos(h, base):
        """Offset of the first non-blank character of the declaration header H that starts at BASE."""
        m = re.search(r"\S", h)
        return base + (m.start() if m else 0)

    def calls(a, b, key):
        """Record the method calls found in text range A..B as references of the symbol KEY."""
        seen = set()
        for m in CALL_RE.finditer(text, a, b):
            n = m.group(1)
            if n in KEYWORDS or n in seen:
                continue
            seen.add(n)
            refs.append(("call", n, key, line_of(m.start())))
        for m in NEW_RE.finditer(text, a, b):
            refs.append(("new", m.group(1), key, line_of(m.start())))

    refs = []
    while True:
        m = DELIM.search(text, pos)
        if not m:
            break
        p, c = m.start(), m.group()
        if c == "}":
            if stack and stack[-1][2] == p:
                stack.pop()
            stmt = pos = p + 1
            continue
        h = text[stmt:p]
        hp = header_pos(h, stmt)
        owner = stack[-1][0] if stack else ""
        okind = stack[-1][1] if stack else ""
        if c == "{":
            h = re.sub(r"@(?!interface)\w+(\([^()]*(?:\([^()]*\)[^()]*)*\))?", " ", h)
            cm = CLASS_RE.search(h)
            if cm and "(" not in h[:cm.start() + 1] and "=" not in h[:cm.start()]:
                kind, name = cm.group(1), cm.group(2)
                rest = h[cm.end():]
                rest = re.sub(r"<[^{]*?>(?=\s|$)", " ", rest) if "<" in rest else rest
                sup = ifs = ""
                em = re.search(r"\bextends\s+(.+?)(?=\bimplements\b|\bpermits\b|$)", rest, re.S)
                im = re.search(r"\bimplements\s+(.+?)(?=\bpermits\b|$)", rest, re.S)
                if em:
                    ts = simple_types(em.group(1))
                    if kind == "interface":
                        ifs = ",".join(ts)
                    elif ts:
                        sup = ts[0]
                if im:
                    ifs = ",".join(simple_types(im.group(1)))
                key = add("class", name, owner, short(f"{kind} {name}" + (f" extends {sup}" if sup else "") + (f" implements {ifs}" if ifs else "")),
                          doc_for(stmt, hp), hp)
                classes.append((key, name, sup, ifs))
                end = match.get(p, len(text))
                spans.append((p, end, key))
                stack.append((name, kind, end, key))
                stmt = pos = p + 1
                continue
            end = match.get(p, len(text))
            if stack and "(" in h and not re.search(r"=[^=]", h.split("(")[0]) and not h.lstrip().startswith("new "):
                pre = h.split("(")[0]
                nm = re.search(r"([A-Za-z_]\w*)\s*$", pre)
                if nm and nm.group(1) not in KEYWORDS:
                    name = nm.group(1)
                    typ = pre[:nm.start()].strip()
                    typ = re.sub(r"@\w+(\([^)]*\))?", "", typ).strip()
                    if name == owner or typ:
                        k = "ctor" if name == owner else "method"
                        key = add(k, name, owner, short(h), doc_for(stmt, hp), hp)
                        spans.append((p, end, key))
                        calls(p, end, key)
            elif stack:
                calls(p, end, stack[-1][3])  # static/instance initializer, anonymous class in a field: attributed to the class
            pos = end + 1
            if not (re.search(r"=[^=]", h) and stack):	# an array/anonymous initializer keeps accumulating until ';'
                stmt = pos
            continue
        # ';'
        if stack and h.strip():
            hh = re.sub(r"@\w+(\([^)]*\))?", " ", h)
            eq = re.search(r"=[^=]", hh)
            before = hh[:eq.start()] if eq else hh
            if "(" in before:  # abstract / interface method
                pre = before.split("(")[0]
                nm = re.search(r"([A-Za-z_]\w*)\s*$", pre)
                if nm and nm.group(1) not in KEYWORDS and pre[:nm.start()].strip() and not re.match(r"\s*(return|throw|import|package)\b", pre):
                    key = add("method", nm.group(1), owner, short(h), doc_for(stmt, hp), hp)
                    spans.append((p, p, key))
            elif okind != "enum" or re.search(r"\s", before.strip()):
                nm = re.search(r"([A-Za-z_]\w*)\s*(?:\[\s*\])*\s*$", before)
                typ = before[:nm.start()].strip() if nm else ""
                if nm and typ and "," not in typ.replace(", ", ",").split("<")[0] and not re.match(r"(import|package|return|throw)\b", typ):
                    key = add("field", nm.group(1), owner, short(before), doc_for(stmt, hp), hp)
        stmt = pos = p + 1
    # TYPE refs (attribute class used as Type.TYPE) and qualifier refs (Type.member, static use of a class)
    span_sorted = sorted(spans, key=lambda s: (s[0], -s[1]))
    starts = [s[0] for s in span_sorted]

    def enclosing(pos):
        """Key of the innermost symbol span containing offset POS, or None."""
        i = bisect.bisect_right(starts, pos) - 1
        while i >= 0:
            if pos <= span_sorted[i][1]:
                return span_sorted[i][2]
            i -= 1
        return None
    for mm in TYPE_RE.finditer(text):
        refs.append(("type", mm.group(1), enclosing(mm.start()), line_of(mm.start())))
    seen = set()
    for mm in QUAL_RE.finditer(text):
        k = enclosing(mm.start())
        if (k, mm.group(1)) not in seen:
            seen.add((k, mm.group(1)))
            refs.append(("qual", mm.group(1), k, line_of(mm.start())))
    return syms, classes, refs


PY_DEF = re.compile(r"^([ \t]*)(?:async\s+)?(def|class)\s+([A-Za-z_]\w*)")
PY_STR = re.compile(r'"""(?:\\.|[^\\])*?"""|\'\'\'(?:\\.|[^\\])*?\'\'\'|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'|#[^\n]*', re.S)


def parse_python(src, rel, module):
    """indent-based: class/def with owner = enclosing class, calls by name per function, `Name.member` qualifier refs."""
    docs = {}
    for m in PY_STR.finditer(src):  # docstring first sentence by start offset
        if m.group(0)[:3] in ('"""', "'''"):
            docs[m.start()] = doc_text(m.group(0)[3:-3] if len(m.group(0)) >= 6 else "")
    doc_pos = sorted(docs)
    text = PY_STR.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), src)
    lines = text.split("\n")
    offs, o = [], 0
    for l in lines:
        offs.append(o)
        o += len(l) + 1
    syms, classes, refs, stack = [], [], [], []  # stack: (indent, name, kind, key)
    n = len(lines)

    def indent(l):
        """Width of the leading whitespace of a line (tabs counted as 4)."""
        return len(l.expandtabs(4)) - len(l.expandtabs(4).lstrip())
    for i, l in enumerate(lines):
        m = PY_DEF.match(l)
        if not m:
            continue
        ind = len(m.group(1).expandtabs(4))
        while stack and stack[-1][0] >= ind:
            stack.pop()
        kind, name = m.group(2), m.group(3)
        j = i
        while j < n and not re.search(r":\s*$", lines[j]) and j < i + 12:
            j += 1
        sig = short(" ".join(x.strip() for x in lines[i:j + 1]))
        end = j + 1
        while end < n and (not lines[end].strip() or indent(lines[end]) > ind):
            end += 1
        while end > j + 1 and not lines[end - 1].strip():
            end -= 1
        doc, has_doc = "", False
        for k in range(j + 1, min(end, j + 8)):	# the docstring is the first statement of the body
            at = bisect.bisect_left(doc_pos, offs[k])
            if at < len(doc_pos) and doc_pos[at] < offs[k] + len(lines[k]) + 1:
                doc, has_doc = docs[doc_pos[at]], True
                break
            if lines[k].strip():
                break
        body = "\n".join(lines[j + 1:end])
        doc_only = has_doc and not body.strip()	# the body is only the docstring (strings and comments are blanked in `lines`)
        owner = next((s[1] for s in reversed(stack) if s[2] == "class"), "")
        key = len(syms)
        base = ""
        if kind == "class":
            bm = re.search(r"\(([^)]*)\)", sig)
            bases = [b.strip().split(".")[-1] for b in (bm.group(1).split(",") if bm else []) if re.match(r"[A-Za-z_][\w.]*$", b.strip())]
            classes.append((key, name, bases[0] if bases else "", ",".join(bases[1:])))
            sig = short(sig.rstrip(":"))
        syms.append(dict(line=i + 1, kind="class" if kind == "class" else ("ctor" if name == "__init__" else "method"), name=name,
                         owner=owner, sig=sig, doc=doc, key=key, doc_only=doc_only))
        seen = set()
        for cm in CALL_RE.finditer(body):
            nm = cm.group(1)
            if nm in PY_KW or nm in seen:
                continue
            seen.add(nm)
            refs.append(("call", nm, key, j + 2 + body.count("\n", 0, cm.start())))
        stack.append((ind, name, kind, key))
    seenq = set()
    for qm in QUAL_RE.finditer(text):
        ln = text.count("\n", 0, qm.start()) + 1
        if (qm.group(1), ln) not in seenq:
            seenq.add((qm.group(1), ln))
            refs.append(("qual", qm.group(1), None, ln))
    return syms, classes, refs


PY_KW = set("if for while with return print isinstance len range str int list dict set tuple super not and or in is lambda yield assert except elif else".split())
GEN_DECL = re.compile(r"\b(class|interface|struct|trait|enum|object|impl)\s+([A-Za-z_]\w*)(?:[^{;\n]*?\bextends\s+([A-Za-z_][\w.]*))?(?:[^{;\n]*?\bimplements\s+([\w., ]+))?")
GEN_FUNC = re.compile(r"\b(?:function\*?|func|fn|fun|def)\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)\s*(?:<[^>(]*>)?\s*\(")
GEN_ARROW = re.compile(r"\b(?:const|let|var|export\s+const)\s+([A-Za-z_]\w*)\s*(?::[^=]+)?=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_]\w*)\s*(?::[^=]+)?=>")


def parse_generic(src, rel, module):
    """line-regex scanner for brace/keyword languages: declarations by keyword, calls by name -> nearest preceding declaration."""
    text, comments = clean(src)
    lines = text.split("\n")
    syms, classes, refs = [], [], []
    cur, cur_cls = None, None
    for i, l in enumerate(lines):
        dm = GEN_DECL.search(l)
        fm = None if dm else (GEN_FUNC.search(l) or GEN_ARROW.search(l))
        if dm and dm.group(1) != "impl":
            key = len(syms)
            sup = (dm.group(3) or "").split(".")[-1]
            ifs = ",".join(x.strip().split(".")[-1] for x in (dm.group(4) or "").split(",") if x.strip())
            syms.append(dict(line=i + 1, kind="class", name=dm.group(2), owner="", sig=short(l), doc="", key=key))
            classes.append((key, dm.group(2), sup, ifs))
            cur = cur_cls = key
        elif fm:
            key = len(syms)
            owner = syms[cur_cls]["name"] if syms and cur_cls is not None and cur_cls < len(syms) and l.startswith((" ", "\t")) else ""
            syms.append(dict(line=i + 1, kind="method", name=fm.group(1), owner=owner, sig=short(l), doc="", key=key))
            cur = key
        for cm in CALL_RE.finditer(l):
            nm = cm.group(1)
            if nm in KEYWORDS or nm in GEN_KW or (fm and nm == fm.group(1)) or (dm and nm == dm.group(2)):
                continue
            refs.append(("call", nm, cur, i + 1))
        for nm in NEW_RE.finditer(l):
            refs.append(("new", nm.group(1), cur, i + 1))
        for tm in QUAL_RE.finditer(l):
            refs.append(("qual", tm.group(1), cur, i + 1))
    return syms, classes, refs


GEN_KW = set("function func fn fun def class struct enum interface typeof await async import from export require console".split())
PARSERS = {".java": parse_java, ".py": parse_python}


def module_of(rel):
    """Module of a relative path: its first folder, or an empty string at the top level."""
    return rel.split("/", 1)[0] if "/" in rel else ""


def walk(root, roots, exts, excl_dirs, inc, exc, out):
    """Collect the files below the ROOTS patterns with a wanted extension into OUT, skipping excluded folders and regexes."""
    seen = set()
    for pat in roots:
        for base in sorted(glob.glob(os.path.join(root, pat))):
            if not os.path.isdir(base):
                continue
            for dp, dn, fn in os.walk(base):
                dn[:] = sorted(d for d in dn if d not in excl_dirs)
                for f in fn:
                    if os.path.splitext(f)[1].lower() not in exts:
                        continue
                    rel = os.path.relpath(os.path.join(dp, f), root).replace(os.sep, "/")
                    if rel in seen or any(r.search(rel) for r in exc) or (inc and not any(r.search(rel) for r in inc)):
                        continue
                    seen.add(rel)
                    out.append(rel)


def find_files(root):
    """List (relative path, kind) of the source files to index (kind `code`) and the configured data files (kind `data`)."""
    excl = set(CFG.get("exclude_dirs", DEFAULT_EXCLUDE_DIRS))
    out = []
    exts = {e.lower() for e in CFG.get("extensions", DEFAULT_EXTS)}
    walk(root, CFG.get("roots", ["."]), exts, excl, [re.compile(x) for x in CFG.get("include_regex", [])],
         [re.compile(x) for x in CFG.get("exclude_regex", [])], out)
    code = [(f, "code") for f in out]
    d = CFG.get("data_files")
    if d and d.get("ref_regex"):
        dout = []
        walk(root, d.get("roots", CFG.get("roots", ["."])), {".xml", ".json", ".yml", ".yaml", ".properties", ".toml", ".txt", ".md", ".html", ".gradle"} if not d.get("extensions") else {e.lower() for e in d["extensions"]},
             excl, [re.compile(d["include_regex"])] if d.get("include_regex") else [], [re.compile(d["exclude_regex"])] if d.get("exclude_regex") else [], dout)
        have = set(out)
        code += [(f, "data") for f in dout if f not in have]
    dc = data_cfg()
    if dc:
        eout = []
        walk(root, dc["roots"] or CFG.get("roots", ["."]), set(dc["extensions"]), excl, [re.compile(x) for x in dc["include_regex"]],
             [re.compile(x) for x in dc["exclude_regex"]], eout)
        m = data_module()
        idx = {f: i for i, (f, _) in enumerate(code)}
        for f in eout:
            if not m.wanted_name(f, dc) or (f in idx and code[idx[f]][1] == "code"):
                continue
            if f in idx:
                code[idx[f]] = (f, "data+dent")
            else:
                code.append((f, "dent"))
    return code


def drop(c, rel):
    """Delete the symbols, classes, references and index rows of the file REL."""
    ids = [r[0] for r in c.execute("select id from sym where path=?", (rel,))]
    c.executemany("delete from fts where rowid=?", [(i,) for i in ids])
    c.execute("delete from cls where path=?", (rel,))
    c.execute("delete from ref where path=?", (rel,))
    c.execute("delete from sym where path=?", (rel,))
    c.execute("delete from dfts where rowid in (select id from dent where path=?)", (rel,))
    c.execute("delete from dent where path=?", (rel,))


def store_file(c, rel, src):
    """Parse the source file REL with the parser of its extension and store its symbols, classes and references; returns the symbol count.

    A function whose body is only its docstring stays in `sym` (so `def NAME` finds it) but is not added to the full-text index."""
    mod = module_of(rel)
    syms, classes, refs = PARSERS.get(os.path.splitext(rel)[1].lower(), parse_generic)(src, rel, mod)
    ids = {}
    for s in syms:
        cur = c.execute("insert into sym(path,module,line,kind,name,owner,sig,doc) values(?,?,?,?,?,?,?,?)",
                        (rel, mod, s["line"], s["kind"], s["name"], s["owner"], s["sig"], s["doc"]))
        ids[s["key"]] = cur.lastrowid
        if s["owner"] in CFG.get("skip_fts_owners", []) and s["kind"] == "field":
            continue  # e.g. thousands of string constants would swamp every free-text query; `def NAME` still finds them
        if s.get("doc_only"):
            continue
        c.execute("insert into fts(rowid,name,owner,sig,doc) values(?,?,?,?,?)",
                  (cur.lastrowid, s["name"].lower() + " " + words(s["name"]), words(s["owner"]) + " " + s["owner"].lower(),
                   words(s["sig"]), s["doc"]))
    c.executemany("insert into cls values(?,?,?,?,?)", [(ids[k], n, rel, sp, i) for k, n, sp, i in classes])
    c.executemany("insert into ref values(?,?,?,?,?)", [(k, n, ids.get(sk), rel, ln) for k, n, sk, ln in refs])
    return len(syms)


def store_data(c, rel, src):
    """Store the references found in a data file by the configured `ref_regex`; returns their count."""
    rx = re.compile(CFG.get("data_files", {}).get("ref_regex", ""))
    n = 0
    for m in rx.finditer(src):
        c.execute("insert into ref values('xml',?,NULL,?,?)", (m.group(1), rel, src.count("\n", 0, m.start()) + 1))
        n += 1
    return n


def store_entries(c, rel, raw):
    """Parse the data file RAW (bytes) with data_index and insert its entries (`dent` + `dfts`); returns the entry count."""
    m = data_module()
    dc = data_cfg()
    mod = module_of(rel)
    n = 0
    for e in m.parse_data(rel, raw, dc):
        cur = c.execute("insert into dent(path,module,line,dkind,ctype,name,owner,sig) values(?,?,?,?,?,?,?,?)",
                        (rel, mod, e["line"], e["dkind"], e["ctype"], e["name"], e["owner"], e["sig"]))
        c.execute("insert into dfts(rowid,name,owner,sig,text) values(?,?,?,?,?)",
                  (cur.lastrowid, e["name"].lower() + " " + m.words_of(e["name"]), m.words_of(e["owner"]) + " " + e["owner"].lower(),
                   m.words_of(e["sig"]), e["text"]))
        n += 1
    return n


def index_signature():
    """Signature of the index schema and the loaded configuration; a change of it forces a full re-read on the next `index`."""
    return json.dumps(CFG, sort_keys=True) + "|2"


def cmd_index(a, quiet=False, paths=None, allow_path=None, timeout=30):
    """Index changed files, optionally restricted to PATHS. Only a full scan advances last_index."""
    root = os.path.abspath(a.root or main_repo(find_project()))	# 9.4.0: a worktree agent refreshes the shared main index
    if PROJECTS and os.path.realpath(root) != find_project():
        sys.exit("index root must match the selected project")
    force_root = getattr(a, "force_root", False)
    if not force_root and _registry().is_home_or_parent(root):
        print(f"refused: {root} is the home directory or one of its ancestors. Pass --force-root to index it.", file=sys.stderr)
        sys.exit(2)
    load_config(root, a.config)
    from contextlib import closing
    with closing(connect(timeout=timeout)) as c:
        return _index_files(c, a, root, force_root, quiet, paths, allow_path)


def _index_files(c, a, root, force_root, quiet, paths, allow_path):
    """Apply a full or partial index update using the caller's open database."""
    # 9.4.0: the shared index belongs to one root; indexing another folder into it would drop every file of the project (a test
    # with a temp repo once replaced a whole project index this way)
    had = c.execute("select v from meta where k='root'").fetchone()
    if had and os.path.normcase(os.path.realpath(had[0])) != os.path.normcase(os.path.realpath(root)) and not force_root:
        print(f"refused: the shared index {db_path()} belongs to {had[0]}, not {root}. Index that project, set SESSION_MASTER_RAG_DIR "
              f"(or CODE_SEARCH_DB) for a separate index, or pass --force-root to replace it.", file=sys.stderr)
        sys.exit(2)
    c.execute("insert or replace into meta values('root', ?)", (root,))
    t0 = time.time()
    sig = index_signature()
    old = c.execute("select v from meta where k='config'").fetchone()
    psig = parser_sig()
    parser_changed = (c.execute("select v from meta where k='parser_sig'").fetchone() or [None])[0] != psig
    if paths is not None and (not old or old[0] != sig or parser_changed):
        raise ValueError("full scan required after a configuration or parser change")
    if old and old[0] != sig:  # configuration changed: files are re-read even if their mtime did not change
        for t in ("files", "sym", "cls", "ref", "fts", "dent", "dfts"):
            c.execute("delete from " + t)
    c.execute("insert or replace into meta values('config', ?)", (sig,))
    known = {r[0]: r[1] for r in c.execute("select path, mtime from files")}
    known_all = set(known)
    if parser_changed:
        known = {}  # parser code changed: re-parse every file once (unchanged mtimes would keep rows of the old parser)
    files = find_files(root)
    if paths is not None:
        files = [(f, kind) for f, kind in files if f in paths]
        known_all.intersection_update(paths)
    dc = data_cfg()
    nf = ns = 0
    reused = 0
    cur = set()
    for rel, kind in files:
        if allow_path and not allow_path(rel):
            continue
        cur.add(rel)
        try:
            mt = os.path.getmtime(os.path.join(root, rel))
        except OSError:  # dangling link, or a file deleted during the walk: skipped, the run goes on
            continue
        if known.get(rel) == mt:
            reused += 1
            continue
        drop(c, rel)
        try:
            with open(os.path.join(root, rel), encoding="utf-8", errors="replace") as fh:
                src = fh.read()
        except OSError:
            continue
        try:
            if kind in ("code",):
                ns += store_file(c, rel, src)
            elif kind in ("data", "data+dent"):
                ns += store_data(c, rel, src)
            if kind in ("dent", "data+dent"):
                try:
                    with open(os.path.join(root, rel), "rb") as fh:
                        raw = fh.read(dc["max_bytes"] + 1)
                    if len(raw) > dc["max_bytes"]:
                        kind = "dentbig"  # counted, not parsed
                    else:
                        ns += store_entries(c, rel, raw)
                except Exception:  # not parsable: counted as dentbad, not retried until the file changes
                    c.execute("delete from dfts where rowid in (select id from dent where path=?)", (rel,))
                    c.execute("delete from dent where path=?", (rel,))
                    kind = "dentbad"
        except Exception as e:  # one bad file never kills the index
            print("parse error", rel, e, file=sys.stderr)
        c.execute("insert or replace into files values(?,?,?)", (rel, mt, kind))
        nf += 1
    removed = known_all - cur
    for rel in removed:
        drop(c, rel)
        c.execute("delete from files where path=?", (rel,))
    c.execute("insert or replace into meta values('parser_sig', ?)", (psig,))
    if paths is None:
        c.execute("insert or replace into meta values('last_index', ?)", (str(time.time()),))
    c.commit()
    a.index_metrics = {"reused": reused, "changed": nf, "removed": len(removed)}
    tot = c.execute("select count(*) from sym").fetchone()[0]
    if quiet:
        return
    if dc:
        kinds = [r[0] for r in c.execute("select kind from files")]
        print(f"data {c.execute('select count(*) from dent').fetchone()[0]} entries from {sum(1 for k in kinds if k.startswith('dent') or k == 'data+dent')} files, "
              f"{kinds.count('dentbig')} skipped (> {dc['max_bytes']} bytes), {kinds.count('dentbad')} unparsable")
    print(f"indexed {nf}/{len(files)} files changed, +{ns} symbols/refs, total {tot} symbols, {time.time()-t0:.1f}s, db {os.path.getsize(db_path())//1024//1024} MB")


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


def _helper_setup(use):
    """Return (helper module, helper settings, state dir, full config) when `q` may rerank with the helper LLM, else None.

    USE is True (--helper), False (--no-helper) or None (the configuration decides). The helper module is only loaded when
    "helper_llm" is configured or switched on by env.
    """
    if use is False:
        return None
    main = main_repo(os.path.abspath(ROOT))
    conf = project_config(main)
    if not (conf.get("helper_llm") or os.environ.get("SESSION_MASTER_HELPER_LLM")):
        return None
    import importlib.util
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = _KL.spec("session_master_helper_llm", os.path.join(os.path.dirname(os.path.abspath(__file__)), "helper_llm.py"))
        H = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(H)
    except Exception:
        return None
    finally:
        sys.dont_write_bytecode = prev
    cfg = H.helper_config(conf, H.state_dir(main, conf))
    if use:
        cfg["search"] = True
    if H.search_mode(cfg) is None:
        return None
    return H, cfg, H.state_dir(main, conf), conf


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
        out = rows(c, "select d.*, bm25(dfts, 10.0, 3.0, 2.0, 1.0) sc from dfts join dent d on d.id=dfts.rowid where dfts match ? "
                      "order by sc limit ?", (fqq, k))
    return out


def cmd_q(a, c=None):
    """Print the symbols best matching the words of a.text (BM25, optionally reranked by the helper LLM), then matching data entries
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
    hs = _helper_setup(getattr(a, "helper", None))
    pool = max(a.k, hs[1]["rerank_top_n"]) if hs else a.k
    rs = rows(c, "select s.*, bm25(fts, 8.0, 3.0, 1.0, 2.0) sc from fts join sym s on s.id=fts.rowid where fts match ? "
                 "order by sc + case s.kind when 'class' then -2 when 'field' then 1 else 0 end limit ?", (fq, pool))
    if hs and len(rs) > 1:
        H, cfg, state, _conf = hs
        order, note = H.rerank(cfg, state, a.text, [H.code_symbol_text(r["kind"], r["owner"], r["name"], r["sig"], r["doc"]) for r in rs],
                               tool="code-search")
        if note:
            print("(" + note + ")", file=sys.stderr)
        if order:
            rs = [rs[i] for i in order]
    rs = rs[:a.k]
    if not rs and not ds:
        print("no match (run `index`?)")
    for r in rs:
        print(fmt(r))
    if ds:
        print(f"-- data ({len(ds)}; --data for data only, --code for code only) --")
        for r in ds:
            print(fmt_data(r))
    return len(rs) + len(ds)


def split_name(n):
    """Split `Owner.name` into (owner, name); a plain name gives (None, name)."""
    return n.split(".", 1) if "." in n else (None, n)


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
    ds = [] if only_code else rows(c, "select * from dent where lower(name)=lower(?) or lower(owner || '.' || name)=lower(?) order by path, line limit ?",
                                   (a.name, a.name, a.n if only_data or not rs else min(a.n, 8)))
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
    if "/" in a.cls or os.path.splitext(a.cls)[1].lower() in (".xml", ".properties", ".json", ".json5", ".yml", ".yaml") + tuple(DEFAULT_EXTS):
        p = a.cls[2:] if a.cls.startswith("./") else a.cls  # a file: its entries or symbols with their lines
        ds = rows(c, "select * from dent where path=? or path like ? order by path, line, id", (p, "%/" + p))
        if ds:
            rx = re.compile(a.regex, re.I) if a.regex else None
            shown = [r for r in ds if rx is None or rx.search(r["name"] + " " + r["sig"])][:limit or 400]
            many = len({r["path"] for r in ds}) > 1
            for r in shown:
                print(f"{r['line']:>5}: {r['ctype']}  {r['sig'][:130]}" + (f"   [{r['path']}]" if many else ""))
            return len(shown)
        ss = rows(c, "select * from sym where path=? or path like ? order by line, id", (p, "%/" + p))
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


def limited(lines, n):
    """Print the first N lines and a note with the number of lines left out."""
    for l in lines[:n]:
        print(l)
    if len(lines) > n:
        print(f"... {len(lines)-n} more (raise -n)")


def cmd_callers(a, c=None):
    """`callers NAME`: print the methods that call NAME (by name) with the file and line of the call."""
    c = c or ready(a)
    rs = rows(c, "select r.line cl, r.path, r.kind rk, s.owner, s.name, s.kind from ref r left join sym s on s.id=r.caller "
                 "where r.name=? and r.kind in ('call','new') order by r.path, r.line", (a.name,))
    if a.module:
        rs = [r for r in rs if r["path"].startswith(a.module)]
    out = []
    for r in rs:
        who = f"{r['owner']}.{r['name']}" if r["owner"] else (r["name"] or "-")
        out.append(f"{r['path']}:{r['cl']}  in {who}" + ("  (new)" if r["rk"] == "new" else ""))
    print(f"{len(out)} call sites of {a.name}() (by name; receiver type not resolved)")
    limited(out, a.n)
    return len(out)


def cmd_callees(a, c=None):
    """`callees SYMBOL`: print the names called from a method or class."""
    c = c or ready(a)
    ow, nm = split_name(a.sym)
    sql = "select s.id, s.owner, s.name, s.path, s.line from sym s where s.name=? and s.kind in ('method','ctor','class')" + (" and s.owner=?" if ow else "")
    ss = rows(c, sql, (nm, ow) if ow else (nm,))
    for s in ss[:5]:
        names = [r[0] for r in c.execute("select name from ref where caller=? and kind='call' group by name order by min(line)", (s["id"],))]
        print(f"{s['path']}:{s['line']}  {s['owner']}.{s['name']}  calls: " + ", ".join(names[:a.n]) + (" ..." if len(names) > a.n else ""))
    if not ss:
        print("no such method")
    return min(len(ss), 5)


def cmd_uses(a, c=None):
    """`uses TYPE`: print the `TYPE.TYPE`, `new TYPE(` and `TYPE.member` uses and the data-file references naming TYPE."""
    c = c or ready(a)
    rs = rows(c, "select r.line cl, r.path, r.kind rk, s.owner, s.name from ref r left join sym s on s.id=r.caller "
                 "where r.name=? and r.kind in ('type','new','qual') order by r.kind, r.path, r.line", (a.type,))
    out = [f"{r['path']}:{r['cl']}  {r['rk'] if r['rk']!='type' else 'TYPE'} in " + (f"{r['owner']}.{r['name']}" if r["owner"] else (r["name"] or "-")) for r in rs]
    xs = rows(c, "select path, count(*) n, min(line) l from ref where kind='xml' and name=? group by path order by path", (a.type,))
    print(f"{len(rs)} Java uses, {len(xs)} XML files with attribute {a.type}")
    limited(out, a.n)
    limited([f"{x['path']}:{x['l']}  xml x{x['n']}" for x in xs], a.n)
    return len(rs) + len(xs)


def cmd_hier(a, c=None):
    """`hier CLASS`: print the superclass chain, the interfaces and the direct subclasses and implementors."""
    c = c or ready(a)
    cl = rows(c, "select * from cls where name=?", (a.cls,))
    if not cl:
        print("no such class")
        return 0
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
    sub = rows(c, "select name, path from cls where super=? or (',' || ifaces || ',') like ? order by name", (a.cls, f"%,{a.cls},%"))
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
    """Record timing and counts only; never persist search text or returned source content.

    Nothing is written when SMK_SEARCH_NO_METRICS is set (the background rounds of index-watch.py)."""
    if os.environ.get("SMK_SEARCH_NO_METRICS"):
        return
    try:
        main = main_repo(find_project())
        sd = project_config(main).get("state_dir")
        st = PROJECTS.state if PROJECTS else _registry().state_dir(main, {"state_dir": sd})
        os.makedirs(st, exist_ok=True)
        mp = os.path.join(st, "sqlite-metrics.jsonl")
        try:
            rel = PC.posix_path(os.path.relpath(db_path(), st))
            if rel.startswith(".."):
                rel = os.path.basename(db_path())
        except Exception:
            rel = "rag/code.sqlite"
        rec = {"ts": round(time.time(), 3), "db": rel, "tool": "code-search", "op": str(op), "ms": round(float(ms), 3), "ok": bool(ok)}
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


def ready(a):
    """Open the index for a search, allowing a read-only copy in restricted environments."""
    if not CFG and ROOT == ".":
        load_config(find_project())
    usage = _KL.load("smk_index_use", os.path.join(os.path.dirname(__file__), "index_use.py"), shared=True)
    return usage.query_connection(db_path(), connect, refresh, a)


def refresh(a, c):
    """Run a quiet incremental index when the last one is older than FRESH_SECONDS (same root as the last `index`).

    Skipped while the db was never built or its configuration signature differs from the current one (an explicit `index`
    rebuilds it); a failure (locked db, missing root) is reported on stderr and the query runs on the existing index.
    """
    meta = dict(c.execute("select k, v from meta").fetchall())
    built = c.execute("select count(*) from files").fetchone()[0] > 0
    if not built or time.time() - float(meta.get("last_index") or 0) <= FRESH_SECONDS:
        return
    root = meta.get("root") or main_repo(find_project())
    if not os.path.isdir(root) or _registry().is_home_or_parent(root):
        return
    load_config(root, None)
    if meta.get("config") != index_signature():
        return
    args = argparse.Namespace(root=root, config=None, force_root=False)
    cmd_index(args, quiet=True)
    a.index_metrics = args.index_metrics


def add_data_filter(p):
    """Add the mutually exclusive --code (code symbols only) and --data (data entries only) flags to the parser P."""
    g = p.add_mutually_exclusive_group()
    g.add_argument("--code", action="store_true", help="code symbols only")
    g.add_argument("--data", action="store_true", help="data entries only (needs code_search.data_entries)")


def parse_args(argv=None):
    """Resolve the command, arguments and defaults shared by CLI and dashboard searches."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("index"); p.add_argument("--root"); p.add_argument("--config"); p.add_argument("--force-root", action="store_true"); p.set_defaults(f=cmd_index)
    p = sp.add_parser("q"); p.add_argument("text"); p.add_argument("-k", type=int, default=12); add_data_filter(p)
    p.add_argument("--helper", dest="helper", action="store_true", default=None, help="rerank with the helper LLM (helper_llm.enabled must be on)")
    p.add_argument("--no-helper", dest="helper", action="store_false", help="keyword order only"); p.set_defaults(f=cmd_q)
    p = sp.add_parser("def"); p.add_argument("name"); p.add_argument("-n", type=int, default=15); add_data_filter(p); p.set_defaults(f=cmd_def)
    p = sp.add_parser("outline"); p.add_argument("cls"); p.add_argument("regex", nargs="?"); p.set_defaults(f=cmd_outline)
    p = sp.add_parser("callers"); p.add_argument("name"); p.add_argument("-n", type=int, default=30); p.add_argument("--module"); p.set_defaults(f=cmd_callers)
    p = sp.add_parser("callees"); p.add_argument("sym"); p.add_argument("-n", type=int, default=40); p.set_defaults(f=cmd_callees)
    p = sp.add_parser("uses"); p.add_argument("type"); p.add_argument("-n", type=int, default=30); p.set_defaults(f=cmd_uses)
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
            result_count = a.f(a)
        else:
            from contextlib import closing
            with closing(ready(a)) as c:
                result_count = a.f(a, c)
        ok = True
    finally:
        _record_sqlite_metric(a.cmd, (time.perf_counter() - t0) * 1000.0, ok=ok,
                              result_count=result_count, index_metrics=getattr(a, "index_metrics", None))
    if a.cmd in ("q", "def", "outline", "callers", "callees", "uses", "hier") and (result_count or 0) < (0 if a.cmd == "hier" else 1):
        sys.exit(1)  # nothing found


if __name__ == "__main__":
    main()

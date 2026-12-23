"""Incremental tool and project-defined records in the owning search database."""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time

from smk.base.errors import KitError
from smk.search import data_index, queries


DEFAULTS = {
    "tools": ["tools/**/*." + ext for ext in ("py", "sh", "mjs", "js", "ps1")],
    "usage": ["docs/tools.md"],
}
EXAMPLE = re.compile(r"(?<![\w./-])(?:\./)?((?:[\w.-]+/)*[\w.-]+\.\w+)\b")
DATED = re.compile(r"(?<!\d)20\d\d[-_]?\d\d[-_]?\d\d(?!\d)")
FULL_SECONDS = 600  # `index --quick` reads every file again when the last full read is older than this
RACY_NS = 3_000_000_000  # a file changed this recently may change again with the same times (coarse disk clocks): not trusted


class Snapshot:
    """What each file looked like on disk when it was last read, so a quick run need not open it again.

    A file counts as unchanged when size, modification time, change time (creation time on Windows), device and file id are the
    ones recorded and the index still holds the content stamp recorded with them (another program writing the index: read again).
    The records live in their own table, so a kit without them reads and writes the same index as before."""

    def __init__(self, db, quick, rebuild=False):
        """Load the records; a run that is not quick, rebuilds the index or is due for a full read trusts none of them."""
        db.execute("create table if not exists file_state(key text primary key, state text, stamp text)")
        self.db = db
        self.now = time.time()
        self.start = time.time_ns()  # taken before any file is looked at
        self.old = {key: (state, stamp) for key, state, stamp in db.execute("select * from file_state")}
        last = db.execute("select v from meta where k='full_index'").fetchone()
        self.full = bool(not quick or rebuild or not last or not 0 <= self.now - float(last[0]) < FULL_SECONDS)
        self.seen = {}

    @staticmethod
    def state(stat, kind):
        """The disk side of a record."""
        return f"{stat.st_mtime_ns}:{stat.st_ctime_ns}:{stat.st_size}:{stat.st_dev}:{stat.st_ino}:{kind}"

    def unchanged(self, key, stat, kind, stamp):
        """True when KEY need not be read: STAT is as recorded and STAMP (None: nothing indexed) is the recorded one."""
        if self.full or stat is None or self.old.get(key) != (self.state(stat, kind), stamp):
            return False
        self.seen[key] = self.old[key]
        return True

    def record(self, key, stat, kind, stamp):
        """Remember that the content STAMP was read from the file STAT describes; STAT must be taken before the read."""
        if stat is not None and max(stat.st_mtime_ns, stat.st_ctime_ns) < self.start - RACY_NS:
            self.seen[key] = (self.state(stat, kind), stamp)

    def finish(self, complete):
        """Write what differs. COMPLETE: every file was looked at, so other records are dropped and a full read gets its time."""
        self.db.executemany("insert or replace into file_state values(?,?,?)",
                            [(k, *v) for k, v in self.seen.items() if self.old.get(k) != v])
        if complete:
            self.db.executemany("delete from file_state where key=?", [(k,) for k in self.old if k not in self.seen])
            if self.full:
                self.db.execute("insert or replace into meta values('full_index', ?)", (str(self.now),))


def settings(cfg, docs):
    """Validate the allowlist before any index changes."""
    catalog = cfg.get("catalog", False) if docs else False
    if catalog is True:
        catalog = {}
    if catalog is not False and (not isinstance(catalog, dict) or catalog.keys() - DEFAULTS.keys()):
        raise KitError("invalid doc_search.catalog settings", code=2)
    sources = {} if catalog is False else dict(DEFAULTS, **catalog)
    adapters = cfg.get("queries", {})
    if not isinstance(adapters, dict):
        raise KitError("expected a mapping of project queries to file patterns", code=2)
    try:
        for key, patterns in adapters.items():
            sources["local:" + queries.adapter(key)] = patterns
        for patterns in sources.values():
            if not isinstance(patterns, list):
                raise ValueError("expected lists of project-relative file patterns")
            for pattern in patterns:
                if not Path(queries.relative(pattern)).parts:
                    raise ValueError("expected a file pattern")
                if any("**" in part and part != "**" for part in pattern.split("/")):
                    raise ValueError("use ** as a complete path component")
    except ValueError as exc:
        raise KitError("invalid search source: " + str(exc), code=2)
    return sources


def header(source):
    """Extract comments, module documentation and literal argument help without importing tools."""
    lines = []
    offset = 0
    for raw in source.splitlines(keepends=True):
        line = raw.strip()
        if not line or line.startswith("#!"):
            offset += len(raw)
            continue
        if not line.startswith(("#", "//", "/*", "*")):
            break
        lines.append(line.lstrip("#/* "))
        offset += len(raw)
    doc = re.match(r'(?s)\s*[ru]?("""|\'\'\')(.+?)\1', source[offset:])
    if doc:
        lines.append(doc[2])
    lines.extend(m[2] for m in re.finditer(r"""\b(?:description|help|usage)\s*=\s*(['"])([^\n]*?)\1""", source))
    return " ".join(" ".join(lines).split())[:4000]


def records(role, path, source, project):
    """Yield name, display text, line and date from one selected source."""
    if role == "tools":
        yield path, header(source[:32768]), 1, ""
        return
    for number, line in enumerate(data_index.READERS.base.split_lines(source), 1):
        if role == "usage":
            for name in dict.fromkeys(EXAMPLE.findall(line[:4000])):
                yield name, line.strip()[:1000], number, ""
        else:
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(row, dict) or row.get("project_id", project) != project:
                continue
            text = row.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            text = " ".join(text.split())[:4000]
            if isinstance(row.get("name"), str) and row["name"].strip():
                yield " ".join(row["name"].split())[:512], text, number, ""


def parser_signature(*paths):
    """Fingerprint the extraction code used to build a set of search rows."""
    digest = hashlib.sha256()
    for path in paths:
        try:
            digest.update(Path(path).read_bytes())
        except OSError:
            digest.update(b"-")
    return digest.hexdigest()


def ensure_file_stamps(db):
    """Upgrade a legacy files table inside the index writer's transaction."""
    if not any(row[1] == "stamp" for row in db.execute("pragma table_info(files)")):
        db.execute("alter table files add column stamp text")


def file_stamp(stat, data):
    """Include the indexed content so restoring a file's timestamp cannot hide edits."""
    return f"{stat.st_mtime_ns}:{stat.st_size}:{hashlib.sha256(data).hexdigest()}"


def same_content(old, new, any_time=False):
    """True when two file stamps match; with ANY_TIME only size and content must (the files of a working copy have new timestamps)."""
    if not old:
        return False
    return old.split(":", 1)[-1] == new.split(":", 1)[-1] if any_time else old == new


def signature(root, project, sources):
    """Bind cached rows to one root, project, extractor revision and source allowlist."""
    revision = parser_signature(__file__, data_index.__file__)
    value = json.dumps([revision, os.path.realpath(root), project, sources], sort_keys=True)
    return hashlib.sha256(value.encode()).hexdigest()


def byte_limit(role):
    """Allow a larger cumulative ledger while keeping single records and other inputs bounded."""
    return 32_000_000 if role == "ledger" else data_index.SOURCE_BYTES


def update(db, root, project, sources, paths, metrics, snapshot=None):
    """Replace changed file ranges inside the caller's transaction. Partial scans retain unrelated rows."""
    prior = db.execute("select v from meta where k='catalog'").fetchone()
    if not prior and not sources:
        return
    root = os.path.realpath(root)
    sig = signature(root, project, sources)
    if not prior or prior[0] != sig:
        if paths is not None:
            raise ValueError("full scan required after a search source change")
        db.execute("create table if not exists catalog_files(role, path, stamp, first, last, primary key(role,path))")
        db.execute("create virtual table if not exists catalog using fts5(name, body, role unindexed, path unindexed, "
                   "line unindexed, day unindexed, tokenize='porter unicode61')")
        db.execute("delete from catalog")
        db.execute("delete from catalog_files")
        db.execute("insert or replace into meta values('catalog', ?)", (sig,))
    old = {(role, path): (stamp, first, last) for role, path, stamp, first, last in db.execute("select * from catalog_files")
           if paths is None or path in paths}
    files = {}
    for role, patterns in sources.items():
        for pattern in patterns:
            for item in Path(root).glob(pattern):
                rel = item.relative_to(root).as_posix()
                if paths is not None and rel not in paths:
                    continue
                if (data_index.SOURCE_EXCLUDE.search(rel) or not data_index.inside_source(root, rel)
                        or not item.is_file()):
                    continue
                try:
                    stat = item.stat()
                except OSError:
                    continue
                if stat.st_size <= byte_limit(role):
                    files[role, rel] = stat
    first = db.execute("select coalesce(max(rowid),0)+1 from catalog").fetchone()[0]
    for key in sorted(files.keys() | old.keys()):
        role, rel = key
        mark = "\0" + role + "\0" + rel
        if snapshot and key in old and key in files and snapshot.unchanged(mark, files[key], "", old[key][0]):
            metrics["reused"] += 1
            continue
        source = data_index.read_source(root, rel, byte_limit(role)) if key in files else None
        stamp = file_stamp(files[key], source.encode()) if source is not None else None
        if snapshot and source is not None:
            snapshot.record(mark, files[key], "", stamp)
        if key in old:
            previous, start, end = old[key]
            if stamp is not None and stamp == previous:
                metrics["reused"] += 1
                continue
            db.execute("delete from catalog where rowid between ? and ?", (start, end))
            db.execute("delete from catalog_files where role=? and path=?", key)
            if source is None:
                metrics["removed"] += 1
        if source is None:
            continue
        last = first - 1
        for name, body, line, day in records(role, rel, source, project):
            last += 1
            db.execute("insert into catalog(rowid,name,body,role,path,line,day) values(?,?,?,?,?,?,?)",
                       (last, name, body, role, rel, line, day))
        db.execute("insert into catalog_files values(?,?,?,?,?)", (role, rel, stamp, first, last))
        first = last + 1
        metrics["changed"] += 1


def _ensure_dated_tool(db):
    """Register once per connection. SQLite forbids replacement while a statement is active."""
    try:
        db.execute("select dated_tool('')").fetchone()
        return
    except sqlite3.OperationalError as exc:
        if "no such function" not in str(exc).lower():
            raise

    def dated_tool(name):
        """Return the SQLite flag for a dated tool name."""
        return int(bool(DATED.search(name)))

    try:
        db.create_function("dated_tool", 1, dated_tool, deterministic=True)
    except sqlite3.NotSupportedError:
        db.create_function("dated_tool", 1, dated_tool)


def matches(db, args):
    """Select ranked matches, joining usage examples only to tools still in the catalog."""
    if args.cmd == "usage":
        return db.execute("select name, body, role, path, line, day from catalog where name=? and role in ('tools','usage') "
                          "and exists(select 1 from catalog_files where role='tools' and path=?) "
                          "order by role,path,line limit ?", (args.query, args.query, args.n))
    terms = list(dict.fromkeys(re.findall(r"[^\W_]+", args.query.lower())))
    if args.cmd != "local":
        terms = [t for t in terms if t not in ("a", "the", "of", "and", "what", "which", "how", "do", "i", "to", "for")]
        if args.cmd == "tool":
            terms = [t for t in terms if t not in ("tool", "tools")]
    if not terms:
        return ()
    joiner = " AND " if args.cmd == "local" else " OR "
    query = joiner.join('"' + term + '"' for term in terms)
    sql = "select name, body, role, path, line, day from catalog where catalog match ? and "
    params = [query]
    if args.cmd == "tool":
        sql += "role in ('tools','usage') and exists(select 1 from catalog_files f where f.role='tools' and f.path=catalog.name)"
        _ensure_dated_tool(db)
        order = "dated_tool(name), bm25(catalog, 5, 1)"
    else:
        sql += "role=?"
        params.append("local:" + args.adapter)
        order = "lower(name)=lower(?) desc, bm25(catalog, 5, 1)"
        params.append(args.query)
    return db.execute(sql + " order by " + order + ",path,line", params)


def search(args, db, root, project, sources):
    """Return only configured records from a matching snapshot. Keep snippets and result counts bounded."""
    if args.cmd == "local" and "local:" + args.adapter not in sources:
        raise KitError("unknown project query", code=2)
    built = db.execute("select 1 from sqlite_master where name='meta'").fetchone()
    prior = built and db.execute("select v from meta where k='catalog'").fetchone()
    if not prior or prior[0] != signature(root, project, sources):
        print("No matching catalog. Check search settings and run index.")
        return 0
    seen = set()
    for name, body, kind, path, line, day in matches(db, args):
        key = name if args.cmd == "tool" else (path, line, name)
        if key in seen:
            continue
        seen.add(key)
        location = f"{path}:{line}"
        label = name if name != path else ""
        if args.cmd == "tool":
            if kind == "usage":
                header_row = db.execute("select path,body from catalog where rowid="
                                        "(select first from catalog_files where role='tools' and path=?)", (name,)).fetchone()
                body = header_row[1][:180] + "  " + body
            if DATED.search(name):
                location += " [job script]"
        print("  ".join(part for part in (day, label.strip(), location, body[:1000 if args.cmd == "usage" else 400]) if part))
        if len(seen) >= args.n:
            break
    if not seen:
        print("no match")
    return len(seen)

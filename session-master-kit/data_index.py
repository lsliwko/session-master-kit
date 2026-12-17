"""File selection, bounded reads and text search for the local source index.

Configuration ("data_entries", every key optional):
  "roots":            folders (globs relative to the project) to scan; default: the "roots" of "code_search"
  "extensions":       [".xml", ".properties", ".json", ".json5", ".yml", ".yaml"]
  "include_regex" / "exclude_regex": a regex or a list of regexes on the relative path (forward slashes)
  "skip_name_suffixes": [] file-name suffixes before the extension that are not indexed, e.g. ["-de", "-fr"] (translated properties)
  "max_bytes":        2000000   larger files are not parsed (counted as skipped)
  "text_cap":         2500      searchable characters per entry
  "xml": {
      "files":    {"<root tag>": "<ctype>"}   one entry per file named after the file stem; ctype from the root tag
                                              (default: the root tag itself)
      "elements": [{"tag": "item", "name_attr": "id", "ctype": "item", "ctype_attr": "kind"}]
                  one extra entry per element `tag` carrying the attribute `name_attr` (name = its value, owner = file stem,
                  ctype = "ctype" or "ctype:<value of ctype_attr>"); text = the element's own content without nested
                  elements of a configured tag; the file entry leaves those elements out of its text
  }
Reader implementations live in readers/.
"""
import glob
import json
import os
import re
import sys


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


def _readers():
    """Load the adjacent package once with the kit loader used by providers."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "readers", "__init__.py")
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        return _KL.load("smk_readers_" + str(hash(path)), path, shared=True)
    finally:
        sys.dont_write_bytecode = prev


READERS = _readers()

registry = READERS.Registry()
DEFAULT_EXTS = READERS.DATA_EXTENSIONS
DEFAULTS = {"max_bytes": 2000000, "text_cap": 2500, "value_cap": 400, "sig_cap": 170, "json_max_depth": 6, "json_max_entries": 400}


def normalize(cfg):
    """Return the effective settings for the "data_entries" value CFG (a dict; `True` = all defaults), or None when disabled."""
    if cfg is True:
        cfg = {}
    if not isinstance(cfg, dict) or cfg.get("enabled") is False:
        return None
    out = dict(DEFAULTS)
    for k in DEFAULTS:
        if isinstance(cfg.get(k), int) and cfg[k] > 0:
            out[k] = cfg[k]
    out["extensions"] = [e.lower() for e in (cfg.get("extensions") or DEFAULT_EXTS)]
    out["roots"] = cfg.get("roots")
    for k in ("include_regex", "exclude_regex"):
        out[k] = cfg.get(k, [])
    out["skip_name_suffixes"] = [s.lower() for s in (cfg.get("skip_name_suffixes") or [])]
    xml = cfg.get("xml") or {}
    out["xml_files"] = dict(xml.get("files") or {})
    out["xml_elements"] = [e for e in (xml.get("elements") or []) if isinstance(e, dict) and e.get("tag") and e.get("name_attr")]
    return out


def wanted_name(rel, cfg):
    """True unless the file name ends with one of the configured `skip_name_suffixes` (before the extension)."""
    stem = os.path.splitext(os.path.basename(rel))[0].lower()
    return not any(stem.endswith(s) for s in cfg["skip_name_suffixes"])


def words_of(name):
    """Searchable form of an identifier: camelCase / digits / underscores / hyphens split into words, lower case."""
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", s)
    return s.lower().replace("_", " ").replace("-", " ")


def configure(readers, settings, declarations):
    """Prepare project-specific data readers once before indexing."""
    global registry
    registry = readers.Registry()
    if settings:
        limits = dict(text_limit=settings["text_cap"], value_limit=settings["value_cap"],
                      entries=settings["json_max_entries"], depth=settings["json_max_depth"])
        for reader in readers.iter_readers():
            if reader.ROLE == "data":
                registry = registry.replacing(type(reader)(**limits))
        registry = registry.replacing(readers.markup.XMLReader(settings["xml_files"], settings["xml_elements"], **limits))
    registry, errors = registry.configured(declarations)
    for message in errors:
        print("code_search." + message, file=sys.stderr)


# Source selection and text queries shared by code search and the data parsers.

SOURCE_EXCLUDE = re.compile(
    r"(?:^|/)(?:\.env(?:[./_-]|$)|\.envrc$|\.npmrc$|\.pypirc$|\.netrc$|"
    r"(?:(?:secrets?|credentials?)(?:[._-][^/]*)?|id_(?:rsa|ed25519|ecdsa|dsa)|"
    r"(?:package-lock|npm-shrinkwrap|composer\.lock|yarn\.lock|pnpm-lock|bun\.lock|cargo\.lock|"
    r"poetry\.lock|pipfile\.lock|gemfile\.lock|uv\.lock)(?:\.json|\.ya?ml)?)(?:/|$))"
    r"|\.(?:min|bundle)\.[^/]+$|\.(?:lock|pem|key|p12|pfx|jks|keystore)$",
    re.I,
)
SOURCE_BYTES = 2_000_000
SOURCE_SCHEMA = """
create table if not exists source_span(path text primary key, first int, last int);
create index if not exists source_last on source_span(last);
create virtual table if not exists source_fts using fts5(text, path unindexed, line unindexed, tokenize='unicode61');
"""


class SearchConfigError(ValueError):
    """A setting is invalid and indexing must leave the existing data intact."""


def compile_patterns(settings, key, section="code_search"):
    """Compile the regular expressions listed under SETTINGS[KEY]; raises SearchConfigError when the value is not a list or a pattern is invalid."""
    value = settings.get(key, [])
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        raise SearchConfigError(f"{section}.{key} must be a list of regular expressions")
    patterns = []
    for item in value:
        try:
            patterns.append(re.compile(item))
        except (TypeError, re.error, OverflowError) as ex:
            raise SearchConfigError(f"invalid {section}.{key} pattern {item!r}: {ex}") from ex
    return patterns


def source_limit(settings):
    """Return the maximum size in bytes of an indexed source file; raises SearchConfigError unless `max_bytes` is a positive integer."""
    limit = settings.get("max_bytes", SOURCE_BYTES)
    if type(limit) is not int or limit <= 0:
        raise SearchConfigError("code_search.max_bytes must be a positive integer")
    return limit


def source_excludes(settings):
    """Return the compiled exclusion patterns: the built-in one plus the configured `exclude_regex` and `exclude_patterns`."""
    return [SOURCE_EXCLUDE] + compile_patterns(settings, "exclude_regex") + compile_patterns(settings, "exclude_patterns")


def source_selection(settings):
    """Return (extensions, filenames, include patterns) that decide which files are indexed; explicit `include_patterns` replace the extension filter."""
    if "include_patterns" in settings:
        return None, (), compile_patterns(settings, "include_patterns")
    extensions = {ext.lower() for ext in settings.get("extensions", registry.extensions)}
    names = () if "extensions" in settings else registry.filenames
    return extensions, names, compile_patterns(settings, "include_regex")


def inside_source(root, relative):
    """Resolve an indexed path; reject a source that moved outside the project."""
    path = os.path.join(root, relative)
    try:
        real = os.path.realpath(path)
        if (os.path.commonpath((root, real)) == root
                and os.path.normcase(real) == os.path.normcase(os.path.abspath(path))):
            return path
    except (OSError, ValueError):
        pass
    return None


def walk_sources(root, roots, selection, excluded_dirs, excludes):
    """Yield the indexable files under the configured roots, skipping excluded directories and patterns and anything that resolves outside ROOT."""
    extensions, names, includes = selection
    seen = set()
    root = os.path.realpath(root)
    if extensions is None and not includes:
        return
    import smk_platform_compat as pc  # registered by the code-search loader
    check_junctions = pc.walk_needs_junction_check()
    for pattern in roots:
        for base in sorted(glob.glob(os.path.join(root, pattern))):
            relative_base = os.path.relpath(base, root).replace(os.sep, "/")
            if (".." in relative_base.split("/") or not inside_source(root, relative_base)
                    or excluded_dirs.intersection(relative_base.lower().split("/"))):
                continue
            for folder, dirs, files in os.walk(base):
                prefix = os.path.relpath(folder, root).replace(os.sep, "/")
                prefix = "" if prefix == "." else prefix + "/"
                dirs[:] = sorted(d for d in dirs if d.lower() not in excluded_dirs
                                 and not any(rx.search(prefix + d + "/") for rx in excludes)
                                 and (not check_junctions or inside_source(root, prefix + d)))
                for name in sorted(files):
                    if extensions is not None and os.path.splitext(name)[1].lower() not in extensions and name.lower() not in names:
                        continue
                    rel = prefix + name
                    if (rel in seen or any(rx.search(rel) for rx in excludes)
                            or (includes and not any(rx.search(rel) for rx in includes))
                            or os.path.islink(os.path.join(folder, name))):
                        continue
                    seen.add(rel)
                    yield rel


def decode_source(raw, path):
    """Decode RAW as UTF-8 (BOM allowed), falling back to the reader's legacy encoding with replacement characters."""
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode(registry.source(path).FALLBACK_ENCODING, "replace")


def read_source(root, path, max_bytes):
    """Return the decoded text of PATH under ROOT, or None when it is excluded, outside ROOT, unreadable, larger than MAX_BYTES or binary."""
    if SOURCE_EXCLUDE.search(path):
        return None
    source = inside_source(root, path)
    if source is None:
        return None
    try:
        with open(source, "rb") as stream:
            raw = stream.read(max_bytes + 1)
    except OSError:
        return None
    return decode_source(raw, path) if len(raw) <= max_bytes and b"\0" not in raw else None


def store_source_lines(db, path, source):
    """Add the non-blank lines of SOURCE to the full-text table and record the row span of PATH."""
    lines = [(line, text) for line, text in enumerate(source.splitlines(), 1) if text.strip()]
    if not lines:
        return
    first = (db.execute("select last from source_span order by last desc limit 1").fetchone() or (0,))[0] + 1
    db.executemany("insert into source_fts(rowid,text,path,line) values(?,?,?,?)",
                   ((first + i, text, path, line) for i, (line, text) in enumerate(lines)))
    db.execute("insert into source_span values(?,?,?)", (path, first, first + len(lines) - 1))


def drop_source_lines(db, path):
    """Remove the full-text rows and the recorded span of PATH, if any."""
    span = db.execute("select first,last from source_span where path=?", (path,)).fetchone()
    if span:
        db.execute("delete from source_fts where rowid between ? and ?", tuple(span))
        db.execute("delete from source_span where path=?", (path,))


def search_source_lines(db, query, limit):
    """Return up to LIMIT (path, line, text) rows whose text matches every word of QUERY, best rank first; empty when there is no usable term or no table."""
    terms = re.findall(r"[^\W_]+", query)
    if not terms or limit <= 0 or not db.execute(
            "select 1 from sqlite_master where type='table' and name='source_fts'").fetchone():
        return []
    query = " AND ".join('"' + term + '"' for term in terms)
    return db.execute("select path,line,text from source_fts where source_fts match ? order by rank limit ?",
                      (query, limit)).fetchall()


def show_source(root, hit, limit, max_bytes):
    """Print the source of the definition HIT (at most LIMIT lines); returns 1 when source was shown and 0 when it is unavailable."""
    path, start, kind, label = hit
    print(f"{path}:{start}  {label}")
    source = read_source(root, path, max_bytes)
    if source is None:
        print("source unavailable")
        return 0
    lines = source.splitlines()
    if not 1 <= start <= len(lines):
        print("indexed line is unavailable; run index")
        return 0
    end = len(lines) if kind == "file" else registry.source(path).extent(lines, start, kind, limit)
    stop = min(end or len(lines), start + limit - 1)
    for number in range(start, stop + 1):
        print(f"{number:>5} | {lines[number - 1]}")
    if (end is None and stop < len(lines)) or (end is not None and end > stop):
        print("... more (raise --lines)")
    return 1


REF_GROUPS = ("defined", "set", "tested", "used")
def line_hits(db, name):
    """Ask readers for exact key hits when structured entries are disabled."""
    if not db.execute("select 1 from sqlite_master where name='source_fts'").fetchone() or not re.search(r"\w", name):
        return []
    phrase = '"' + name.replace('"', '""') + '"'
    matches = []
    for path, line, text in db.execute(
            "select path,line,text from source_fts where source_fts match ? order by path,line",
            (phrase,)):
        kind = registry.source(path).line_definition(text, name)
        if kind:
            matches.append((path, line, kind, text.strip()[:170]))
    return matches


def find_source_refs(root, paths, name, positions, max_bytes, extra=None):
    """Find literal occurrences in indexed text, grouped once per path/line/category."""
    groups = {group: {} for group in REF_GROUPS}
    literal = re.compile(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])")
    for path in paths:
        source = read_source(root, path, max_bytes)
        if source is None:
            continue
        reader = registry.source(path)
        marks = positions.get(path, {})
        if name not in source and not marks:
            continue
        if extra:
            for key, group in extra(path, source, name).items():
                marks.setdefault(key, set()).add(group)
        for number, line in enumerate(source.splitlines(), 1):
            location = path, number
            markers = marks.get(number, set())
            for occurrence in literal.finditer(line):
                group = reader.classify(line, occurrence)
                if "defined" in markers and group in ("set", "used"):
                    group = "defined"
                groups[group][location] = line
            for group in markers:
                groups[group][location] = line
    return groups


def print_source_refs(groups, limit):
    """Print the reference GROUPS in fixed order, at most LIMIT lines each (all when None); returns the number of references printed."""
    total = 0
    for category in REF_GROUPS:
        matches = groups[category]
        print(f"-- {category} ({len(matches)}) --")
        for (path, line), text in list(matches.items())[:limit]:
            print(f"{path}:{line}  {text.strip()[:240]}")
        if limit is not None and len(matches) > limit:
            print(f"... {len(matches) - limit} more (raise -n)")
        total += len(matches) if limit is None else min(len(matches), limit)
    return total

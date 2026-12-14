"""data_index: parsers for the data files indexed as key/value entries by code-search.py (XML, .properties, JSON/JSON5, YAML).

Stdlib only. Enabled by the configuration key "code_search"."data_entries" (see `normalize`). Every parser returns a list of entries,
dicts with the keys line, dkind (xml|props|json|yaml), ctype, name, owner, sig, text:
  name  = what `def NAME` finds (XML: file stem or element name attribute; properties/JSON/YAML: the key)
  owner = grouping (file stem for properties, dotted parent path for JSON/YAML, file stem for XML elements)
  sig   = one display line, text = searchable words (attribute values, element texts, values), capped.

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
Python entry points: normalize(cfg), parse_data(rel, raw, cfg), wanted_name(rel, cfg), words_of(name).
"""
import bisect
import json
import os
import re
from xml.parsers import expat

DEFAULT_EXTS = [".xml", ".properties", ".json", ".json5", ".yml", ".yaml"]
DEFAULTS = {"max_bytes": 2000000, "text_cap": 2500, "value_cap": 400, "sig_cap": 170, "json_max_depth": 6, "json_max_entries": 400}
NUMERIC_RE = re.compile(r"^[-+\d.,:%\s]*$")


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
        v = cfg.get(k) or []
        out[k] = [v] if isinstance(v, str) else list(v)
    out["skip_name_suffixes"] = [s.lower() for s in (cfg.get("skip_name_suffixes") or [])]
    xml = cfg.get("xml") or {}
    out["xml_files"] = dict(xml.get("files") or {})
    out["xml_elements"] = [e for e in (xml.get("elements") or []) if isinstance(e, dict) and e.get("tag") and e.get("name_attr")]
    return out


def wanted_name(rel, cfg):
    """True unless the file name ends with one of the configured `skip_name_suffixes` (before the extension)."""
    stem = os.path.splitext(os.path.basename(rel))[0].lower()
    return not any(stem.endswith(s) for s in cfg["skip_name_suffixes"])


class Node(object):
    """One XML element: tag, attrs, 1-based start line, child nodes and the character data directly inside it."""
    __slots__ = ("tag", "attrs", "line", "kids", "chunks")

    def __init__(self, tag, attrs, line):
        """Create an empty node."""
        self.tag, self.attrs, self.line, self.kids, self.chunks = tag, attrs, line, [], []

    def text(self):
        """Own character data, whitespace collapsed."""
        return re.sub(r"\s+", " ", "".join(self.chunks)).strip()


def parse_xml_tree(raw):
    """Root Node of the XML bytes RAW (line numbers kept); bytes that are not valid for the declared encoding are retried as
    Windows-1252. Raises expat.ExpatError when the document is not well-formed."""
    def run(data):
        """Parse bytes DATA with a fresh expat parser."""
        p = expat.ParserCreate()
        p.buffer_text = True
        stack, roots = [], []

        def start(tag, attrs):
            """Open an element."""
            n = Node(tag, attrs, p.CurrentLineNumber)
            (stack[-1].kids if stack else roots).append(n)
            stack.append(n)

        def end(tag):
            """Close an element."""
            stack.pop()

        def chars(d):
            """Collect character data (CDATA included)."""
            if stack:
                stack[-1].chunks.append(d)
        p.StartElementHandler, p.EndElementHandler, p.CharacterDataHandler = start, end, chars
        p.Parse(data, True)
        return roots[0]
    try:
        return run(raw)
    except expat.ExpatError:
        txt = raw.decode("cp1252", "replace")
        txt = re.sub(r"^﻿?\s*<\?xml[^>]*\?>", "", txt)
        return run(txt.encode("utf-8"))


def _skip_value(v):
    """True for values not worth searching: empty, numbers, booleans."""
    return not v or NUMERIC_RE.match(v) is not None or v.lower() in ("true", "false", "yes", "no", "none")


def gather(node, cap, value_cap, skip=()):
    """Searchable text of NODE: attribute values and element texts in document order (no numbers/booleans, no repeats, each value
    cut at VALUE_CAP, total at CAP); child elements whose tag is in SKIP are left out."""
    out, seen, total = [], set(), [0]

    def add(v):
        """Append one value when it is new and the cap allows."""
        v = re.sub(r"\s+", " ", v).strip()[:value_cap]
        if _skip_value(v) or v in seen or total[0] >= cap:
            return
        seen.add(v)
        out.append(v)
        total[0] += len(v) + 1

    def rec(n):
        """Depth-first walk."""
        for k in sorted(n.attrs):
            add(n.attrs[k])
        add(n.text())
        for c in n.kids:
            if c.tag not in skip:
                rec(c)
    rec(node)
    return " ".join(out)[:cap]


def words_of(name):
    """Searchable form of an identifier: camelCase / digits / underscores / hyphens split into words, lower case."""
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", s)
    return s.lower().replace("_", " ").replace("-", " ")


def _entry(cfg, line, dkind, ctype, name, owner, sig, text):
    """Entry dict (see the module docstring); the signature is squeezed and capped."""
    return dict(line=line, dkind=dkind, ctype=ctype, name=name, owner=owner,
                sig=re.sub(r"\s+", " ", sig).strip()[:cfg["sig_cap"]], text=text)


def parse_xml(rel, raw, cfg):
    """Entries of one XML file: the file entry (named after the stem) plus one entry per configured element; raises
    expat.ExpatError for a broken file."""
    root = parse_xml_tree(raw)
    stem = os.path.splitext(os.path.basename(rel))[0]
    elems = {e["tag"]: e for e in cfg["xml_elements"]}
    out = []
    ctype = cfg["xml_files"].get(root.tag, root.tag)
    out.append(_entry(cfg, root.line, "xml", ctype, stem, "", "%s %s" % (root.tag, stem),
                      gather(root, cfg["text_cap"], cfg["value_cap"], skip=tuple(elems))))
    if elems:
        stack = [root]
        while stack:
            n = stack.pop()
            stack.extend(reversed(n.kids))
            e = elems.get(n.tag)
            if e and n.attrs.get(e["name_attr"]):
                ct = e.get("ctype") or n.tag
                if e.get("ctype_attr") and n.attrs.get(e["ctype_attr"]):
                    ct += ":" + n.attrs[e["ctype_attr"]]
                nm = n.attrs[e["name_attr"]]
                out.append(_entry(cfg, n.line, "xml", ct, nm, stem, "%s %s (%s)" % (n.tag, nm, ct),
                                  gather(n, cfg["text_cap"], cfg["value_cap"], skip=tuple(elems))))
    return out


def parse_properties(rel, raw, cfg):
    """One entry per key of a .properties file (decoded as ISO-8859-1, `\\uXXXX` escapes and continuation lines handled)."""
    stem = os.path.splitext(os.path.basename(rel))[0]
    lines = raw.decode("latin-1").split("\n")
    out, i = [], 0
    while i < len(lines):
        ln = lines[i].rstrip("\r")
        if ln.strip() and ln.lstrip()[0] not in "#!" and ("=" in ln or ":" in ln):
            m = re.match(r"\s*((?:\\.|[^=:\s\\])+)\s*[=:\s]\s*(.*)$", ln)
            if m:
                key, val, start = m.group(1), m.group(2), i + 1
                while val.endswith("\\") and not val.endswith("\\\\") and i + 1 < len(lines):
                    i += 1
                    val = val[:-1] + lines[i].strip().rstrip("\r")
                val = re.sub(r"\\u([0-9a-fA-F]{4})", lambda x: chr(int(x.group(1), 16)), val).replace("\\n", " ")
                out.append(_entry(cfg, start, "props", "props", key, stem, "%s = %s" % (key, val), val[:cfg["text_cap"]]))
        i += 1
    return out


def _scalar(v):
    """Display text of a JSON/YAML scalar (None for containers)."""
    if isinstance(v, (dict, list)):
        return None
    return str(v)


def _flatten(cfg, obj, locate, dkind, out, path="", depth=0):
    """Depth-first flatten of a parsed JSON/YAML object into entries (scalars plus dict keys up to depth 2), bounded by the
    configured depth and entry limits; LOCATE(key) gives the line of the next occurrence of that key."""
    if len(out) >= cfg["json_max_entries"] or depth > cfg["json_max_depth"]:
        return
    items = obj.items() if isinstance(obj, dict) else enumerate(obj) if isinstance(obj, list) else ()
    for k, v in items:
        if len(out) >= cfg["json_max_entries"]:
            return
        key = str(k)
        line = locate(key) if isinstance(obj, dict) else locate(None)
        p = "%s.%s" % (path, key) if path else key
        leaf = key if isinstance(obj, dict) else "%s[%s]" % (path.rsplit(".", 1)[-1], key)
        s = _scalar(v)
        if s is not None:
            if not s:
                continue
            out.append(_entry(cfg, line, dkind, dkind, leaf, path, "%s = %s" % (p, s), s[:cfg["value_cap"]]))
        else:
            if isinstance(obj, dict) and depth <= 1:
                out.append(_entry(cfg, line, dkind, dkind, leaf, path, "%s {%d}" % (p, len(v)), ""))
            _flatten(cfg, v, locate, dkind, out, p, depth + 1)


def _locator(text):
    """Function(key) -> line of the next `"key"` (or `key:` / `key`) after the previous hit; the last line is reused when nothing is found."""
    nl = [m.start() for m in re.finditer("\n", text)]
    st = {"pos": 0, "line": 1}

    def locate(key):
        """Line of the next occurrence of KEY (None: keep the last line)."""
        if key is not None:
            for pat in ('"%s"' % key, key + ":", key):
                i = text.find(pat, st["pos"])
                if i >= 0:
                    st["pos"], st["line"] = i + 1, bisect.bisect_left(nl, i) + 1
                    break
        return st["line"]
    return locate


def _strip_json5(text):
    """Comments, trailing commas and unquoted keys removed so `json.loads` can read tolerant JSON5 (string contents untouched)."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i:j + 1])
            i = j + 1
        elif text.startswith("//", i):
            while i < n and text[i] != "\n":
                i += 1
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            out.append(re.sub(r"[^\n]", "", text[i:j + 2 if j >= 0 else n]))
            i = j + 2 if j >= 0 else n
        else:
            out.append(c)
            i += 1
    s = "".join(out)
    s = re.sub(r",(\s*[}\]])", r"\1", s)
    return re.sub(r"([{,]\s*)([A-Za-z_$][\w$]*)(\s*:)", r'\1"\2"\3', s)


def parse_json(rel, raw, cfg):
    """Flattened entries of a JSON / JSON5 file (dotted path, scalar value); raises ValueError when it cannot be read."""
    text = raw.decode("utf-8-sig", "replace")
    obj = json.loads(_strip_json5(text) if rel.lower().endswith(".json5") else text)
    out = []
    _flatten(cfg, obj, _locator(text), "json", out)
    return out


def parse_yaml(rel, raw, cfg):
    """Small indentation-based YAML reader (mappings, `- ` lists, scalars; no anchors/flow/multiline); entries like JSON."""
    text = raw.decode("utf-8-sig", "replace")
    root = {}
    stack = [(-1, None, root)]  # (indent, key, container)
    lines = text.split("\n")
    for li, ln in enumerate(lines):
        s = re.sub(r"\s+#.*$", "", ln.rstrip("\r"))
        if not s.strip() or s.lstrip().startswith("#") or s.strip() in ("---", "..."):
            continue
        ind = len(s) - len(s.lstrip())
        body = s.strip()
        while len(stack) > 1 and stack[-1][0] >= ind:
            stack.pop()
        parent = stack[-1][2]
        if body.startswith("- "):
            item = body[2:].strip()
            if not isinstance(parent, list):
                continue
            m = re.match(r"([\w.\-/$]+):\s*(.*)$", item)
            if m:
                d = {m.group(1): m.group(2).strip("'\"")} if m.group(2) else {}
                parent.append(d)
                stack.append((ind, None, d))
            else:
                parent.append(item.strip("'\""))
            continue
        m = re.match(r"([\w.\-/$ ]+?):\s*(.*)$", body)
        if not m or not isinstance(parent, dict):
            continue
        k, v = m.group(1), m.group(2)
        if v == "":
            nxt = next((x for x in lines[li + 1:] if x.strip() and not x.strip().startswith("#")), "")
            child = [] if nxt.strip().startswith("- ") else {}
            parent[k] = child
            stack.append((ind, k, child))
        else:
            parent[k] = v.strip("'\"")
    out = []
    _flatten(cfg, root, _locator(text), "yaml", out)
    return out


def parse_data(rel, raw, cfg):
    """Entries of the data file REL (bytes RAW) under the settings CFG from `normalize`; the caller catches parser exceptions
    (expat.ExpatError, ValueError ...)."""
    low = rel.lower()
    if low.endswith(".xml"):
        return parse_xml(rel, raw, cfg)
    if low.endswith(".properties"):
        return parse_properties(rel, raw, cfg)
    if low.endswith((".json", ".json5")):
        return parse_json(rel, raw, cfg)
    return parse_yaml(rel, raw, cfg)

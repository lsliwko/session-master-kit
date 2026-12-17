"""XML entries."""
import re
from typing import Mapping, Match, Optional, Sequence
from .base import Options, Result, Source
from .data import DataReader, entry
from xml.parsers import expat

NUMERIC_RE = re.compile(r"^[-+\d.,:%\s]*$")


class Node(object):
    """One XML element: tag, attrs, 1-based start line, child nodes and the character data directly inside it."""
    __slots__ = ("tag", "attrs", "line", "kids", "chunks")

    def __init__(self, tag, attrs, line):
        """Create an empty node."""
        self.tag, self.attrs, self.line, self.kids, self.chunks = tag, attrs, line, [], []

    def text(self) -> str:
        """Own character data, whitespace collapsed."""
        return re.sub(r"\s+", " ", "".join(self.chunks)).strip()


    def child(self, tag: str) -> Optional["Node"]:
        """First direct child with this tag, else None."""
        for k in self.kids:
            if k.tag == tag:
                return k
        return None

    def ctext(self, tag: str) -> str:
        """Text of the first direct child `tag` ('' when missing)."""
        k = self.child(tag)
        return k.text() if k is not None else ""


def parse_xml_tree(raw: bytes) -> Node:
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


def gather(node: Node, cap: int = 2500, value_cap: int = 400, skip: tuple = ()) -> str:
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


XML_TOKEN = re.compile(r"<!--.*?-->|<!\[CDATA\[.*?\]\]>|<(/?)([\w:.-]+)(?:[^<>\"']|\"[^\"]*\"|'[^']*')*>", re.S)


class XMLReader(DataReader):
    """Read XML entries."""
    NAME, LABEL = "xml", "XML"
    EXTENSIONS = ('.xml',)
    FALLBACK_ENCODING = "cp1252"

    def __init__(self, files: Optional[Mapping[str, str]] = None,
                 elements: Sequence[Mapping[str, str]] = (), **limits: int) -> None:
        """Bind file kinds and the attributes that name individual elements."""
        super().__init__(**limits)
        self.files = dict(files or {})
        self.elements = tuple(dict(spec) for spec in elements)

    def classify(self, line: str, occurrence: Match[str]) -> str:
        """Treat literal XML text as usage unless a definition marks it."""
        return "used"

    def extent(self, lines: Sequence[str], start: int, kind: str, cap: int) -> Optional[int]:
        """Stop at the matching XML end tag."""
        text = "\n".join(lines[start - 1:start + cap])
        stack = []
        for token in XML_TOKEN.finditer(text):
            if not token.group(2):
                continue
            if token.group(1):
                if not stack or stack.pop() != token.group(2):
                    break
            elif not token.group().endswith("/>"):
                stack.append(token.group(2))
            if not stack:
                return start + text.count("\n", 0, token.end())
        return None

    def parse(self, source: Source, options: Options = Options()) -> Result:
        """Entries of one XML file: the file entry (named after the stem) plus one entry per configured element; raises
        expat.ExpatError for a broken file."""
        rel, limit = source.path, options.signature_limit
        raw = source.raw or source.text.encode("utf-8")

        root = parse_xml_tree(raw)
        stem = rel.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        elems = {e["tag"]: e for e in self.elements}
        out = []
        ctype = self.files.get(root.tag, root.tag)
        out.append(entry(limit, root.line, "xml", ctype, stem, "", "%s %s" % (root.tag, stem),
                          gather(root, self.text_limit, self.value_limit, skip=tuple(elems))))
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
                    out.append(entry(limit, n.line, "xml", ct, nm, stem, "%s %s (%s)" % (n.tag, nm, ct),
                                      gather(n, self.text_limit, self.value_limit, skip=tuple(elems))))
        return Result(data=tuple(out))


READER = XMLReader()

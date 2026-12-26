"""Java declarations and references."""
import bisect
import re
from typing import Callable, Iterable, Optional
from .base import Definition, Hierarchy, Options, Reader, Reference, Result, Source
from .syntax import CALL_RE, QUAL_RE, NEW_RE, KEYWORDS, short, doc_text, simple_types, TYPE_RE, DELIM

from .scan import Block, Quote, Syntax, mask, braces

CLASS_RE = re.compile(r"(?:^|[\s)])(class|interface|enum|record|@interface)\s+([A-Za-z_]\w*)")
WRITE_RE = re.compile(r"(?<![\w$])(?!(?:return|yield|else|do|assert)\b)([\w$]+)"
                      r"(?=(?:\s*\[[^\[\]\n]{0,80}\])*\s*(=(?!=)|(?:>>>|>>|<<|[+\-*/%&|^])=|\+\+|--))"
                      r"|(?:\+\+|--)\s*(?:[\w$]+\s*\.\s*)*([\w$]+)(?![\w$]|\s*\.)")
PREVIOUS = re.compile(r"([\w$]+|]|(?<!-)>)\s*$")


ANNOTATION = re.compile(r"@(?!interface\b)[\w.]+(?:\s*\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\))?")
METHOD_REF = re.compile(r"([\w$\]>)]*)\s*::\s*(?:<[^<>]*>\s*)?([A-Za-z_]\w*)")


def method_references(text, enclosing, line_of):
    """`X::name` references of masked Java; `X::new` counts as a `new X`."""
    for match in METHOD_REF.finditer(text):
        name, kind = match[2], "mref"
        if name == "new":
            name, kind = re.sub(r"\W+$", "", match[1]), "new"
        if name and name[0].isalpha():
            yield Reference(line_of(match.start(2)), kind, name, enclosing(match.start(2)))


def assignments(text, enclosing, line_of):
    """Find named writes in masked Java. A preceding type distinguishes a declaration initializer."""
    for match in WRITE_RE.finditer(text):
        group = 1 if match[1] else 3
        name = match[group]
        if name in KEYWORDS or name[0].isdigit():
            continue
        pos = match.start(group)
        kind = "write"
        if match[2] == "=":
            previous = PREVIOUS.search(text, max(0, pos - 100), pos)
            if previous and previous[1] not in ("return", "throw", "case", "yield", "else", "do", "assert"):
                kind = "init"
        yield Reference(line_of(pos), kind, name, enclosing(pos))


def _parse(reader, src, limit):
    """Collect members and reference edges from balanced declarations."""
    comments = []
    text = mask(src, reader.SYNTAX, comments)
    nl = [m.start() for m in re.finditer("\n", text)]
    cstarts = [c[0] for c in comments]
    match = dict(braces(text))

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
    def add(kind, name, owner, sig, doc, p):
        """Append a symbol to the result and return its key."""
        key = len(syms)
        syms.append(Definition(line_of(p), kind, name, sig[:limit], owner, doc))
        return key

    def header_pos(h, base):
        """Offset of the first non-blank character of the declaration header H that starts at BASE, annotations left out."""
        m = re.search(r"\S", ANNOTATION.sub(lambda a: " " * len(a[0]), h)) or re.search(r"\S", h)
        return base + (m.start() if m else 0)

    def calls(a, b, key):
        """Record the method calls found in text range A..B as references of the symbol KEY."""
        seen = set()
        for m in CALL_RE.finditer(text, a, b):
            n = m.group(1)
            if n in KEYWORDS or n in seen:
                continue
            seen.add(n)
            refs.append(Reference(line_of(m.start()), "call", n, key))
        for m in NEW_RE.finditer(text, a, b):
            refs.append(Reference(line_of(m.start()), "new", m.group(1), key))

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
                classes.append(Hierarchy(key, sup, tuple(ifs.split(",")) if ifs else ()))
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
        refs.append(Reference(line_of(mm.start()), "type", mm.group(1), enclosing(mm.start())))
    refs.extend(assignments(text, enclosing, line_of))
    refs.extend(method_references(text, enclosing, line_of))
    refs.extend(reader.extra(text, enclosing, line_of))
    seen = set()
    for mm in QUAL_RE.finditer(text):
        k = enclosing(mm.start())
        if (k, mm.group(1)) not in seen:
            seen.add((k, mm.group(1)))
            refs.append(Reference(line_of(mm.start()), "qual", mm.group(1), k))
    return syms, classes, refs


class JavaReader(Reader):
    """Extract Java symbols and their references."""
    NAME, LABEL = "java", "Java"
    EXTENSIONS = ('.java',)
    SUPPORTS = Reader.SUPPORTS + ("callers", "callees", "hier", "writers")
    INDEX_LINES = False
    SYNTAX = Syntax(("//",), (Block("/*", "*/"),), (Quote('"""', multiline=True), Quote('"'), Quote("'")))

    def extra(self, text: str, enclosing: Callable[[int], Optional[int]],
              line_of: Callable[[int], int]) -> Iterable[Reference]:
        """Yield additional project references from masked source."""
        return ()

    def parse(self, source: Source, options: Options = Options()) -> Result:
        """Return declarations with file-local reference keys."""
        symbols, classes, refs = _parse(self, source.text, options.signature_limit)
        return Result(tuple(symbols), tuple(refs), tuple(classes))


READER = JavaReader()

"""Small declaration readers with optional name-based call extraction."""
import re
from typing import Iterable, Tuple

from .base import Definition, Hierarchy, Options, Reader, Reference, Result, Source
from .scan import C_STYLE, mask
from .syntax import CALL_RE, KEYWORDS, NEW_RE, QUAL_RE

_SKIP = KEYWORDS.union("function func fn fun def class struct enum interface typeof await async import from export require console".split())
_BASE = re.compile(r"\bextends\s+([\w.]+)")
_METHOD_REF = re.compile(r"::\s*([A-Za-z_]\w*)")
_INTERFACES = re.compile(r"\bimplements\s+([\w., ]+)")


class LineReader(Reader):
    """Share matching, owner tracking and graph construction across small readers."""
    SYNTAX = C_STYLE
    SUPPORTS = Reader.SUPPORTS + ("callers", "callees", "hier")
    RULES = ()
    METHOD_REFS = False	# `X::name` refers to a method

    def declarations(self, line: str, original: str) -> Iterable[Tuple[str, str]]:
        """Match anchored grammar rules or a leading keyword and name."""
        for kind, pattern in self.RULES:
            match = pattern.match(line)
            if match:
                yield kind, match.group(1)
                return
        if self.PATTERNS:
            found = self._keyword(line)
            if found:
                yield found

    def parse(self, source: Source, options: Options = Options()) -> Result:
        """Match masked lines and associate calls with the nearest declaration."""
        rows, refs, bases = [], [], []
        current, owner, depth = None, "", 0
        cleaned = mask(source.text, self.SYNTAX)
        for n, (raw, line) in enumerate(zip(source.text.split("\n"), cleaned.split("\n")), 1):
            text = line.strip()
            if not text:
                continue
            names = set()
            for kind, name in self.declarations(text, raw.strip()):
                names.add(name)
                current = len(rows)
                if kind == "class":
                    parent, interfaces = _BASE.search(text), _INTERFACES.search(text)
                    bases.append(Hierarchy(current, parent.group(1).split(".")[-1] if parent else "",
                                           tuple(i.strip().split(".")[-1] for i in interfaces.group(1).split(",")
                                                 if i.strip()) if interfaces else ()))
                member = owner if depth and kind != "class" else ""
                rows.append(Definition(n, kind, name, raw.strip()[:options.signature_limit], member))
                if kind in ("class", "struct", "trait", "object", "interface"):
                    owner = name
            depth = max(0, depth + line.count("{") - line.count("}"))
            if not depth:
                owner = ""
            if "callers" in self.SUPPORTS:
                for match in CALL_RE.finditer(text):
                    name = match.group(1)
                    if name not in names and name not in _SKIP:
                        refs.append(Reference(n, "call", name, current))
                for kind, pattern in (("new", NEW_RE), ("qual", QUAL_RE)):
                    refs.extend(Reference(n, kind, m.group(1), current) for m in pattern.finditer(text))
                if self.METHOD_REFS:
                    refs.extend(Reference(n, "mref", m.group(1), current) for m in _METHOD_REF.finditer(text) if m.group(1) != "class")
        return Result(tuple(rows), tuple(refs), tuple(bases))

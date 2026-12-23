"""Public reader contract and the default keyword-driven implementation."""
import re
from typing import Match, Sequence, NamedTuple, Optional, Tuple

from .scan import Syntax, mask, braces


class Definition(NamedTuple):
    """One definition. Its position in Result.definitions is its file-local key."""
    line: int
    kind: str
    name: str
    signature: str
    owner: str = ""
    doc: str = ""
    doc_only: bool = False


class Reference(NamedTuple):
    """A use by name. Caller is a definition index, or None outside a definition."""
    line: int
    kind: str
    name: str
    caller: Optional[int] = None


class Hierarchy(NamedTuple):
    """Base class and additional interfaces of one definition."""
    key: int
    parent: str = ""
    interfaces: Tuple[str, ...] = ()


class DataRow(NamedTuple):
    """One structured entry, with a short signature and separate search text."""
    line: int
    format: str
    kind: str
    name: str
    owner: str
    signature: str
    text: str


class Chunk(NamedTuple):
    """A document section or part of one, with inclusive line numbers."""
    first: int
    last: int
    heading: str
    text: str


class Result(NamedTuple):
    """Ordered, immutable records for one file. Empty groups require no work."""
    definitions: Tuple[Definition, ...] = ()
    references: Tuple[Reference, ...] = ()
    hierarchy: Tuple[Hierarchy, ...] = ()
    data: Tuple[DataRow, ...] = ()
    chunks: Tuple[Chunk, ...] = ()
    recovered: bool = False


class Options(NamedTuple):
    """Extraction settings after validation by the application."""
    signature_limit: int = 170


def lines_to_lf(text: str) -> str:
    """TEXT with CR and CRLF line ends turned into LF, the line ends of symbols and editors."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def split_lines(text: str) -> list:
    """The lines of TEXT ended by LF, CR or CRLF only; a form feed, U+2028 and the like are text."""
    lines = lines_to_lf(text).split("\n")
    if not lines[-1]:
        lines.pop()
    return lines


class _Source(NamedTuple):
    """The fields of a source file, before its text is normalized."""
    path: str
    text: str
    raw: bytes = b""


class Source(_Source):
    """Project-relative path, decoded text and optional original input bytes. CR and CRLF in the text become LF; the bytes stay."""
    __slots__ = ()

    def __new__(cls, path: str, text: str, raw: bytes = b""):
        """Create the source with the line ends of its text turned into LF."""
        return super().__new__(cls, path, lines_to_lf(text), raw)


class Pattern(NamedTuple):
    """A leading keyword followed by a name, and the kind to emit."""
    keyword: str
    kind: str


_WORD = re.compile(r"[^\W\d]\w*")


REF_TEST = re.compile(r"^\s*(?:if|elif|elseif|unless|while|until|assert|case|test)\b|\[\[")
REF_COMPARE = re.compile(r"\s*(?:===?|!==?|<=|>=|<(?![<-])|>(?![>=]))")
REF_SET = re.compile(r"\s*(?:\+\+|--|(?:<<|>>|[-+*/%&|^:])?=(?!=|>))")


class Reader:
    """Declare immutable syntax and patterns, or override parse for a grammar."""
    ROLE = "code"
    NAME = ""
    LABEL = ""
    EXTENSIONS = ()
    FILENAMES = ()
    SYNTAX = Syntax()
    MODIFIERS = ()
    PATTERNS = ()
    SUPPORTS = ("def", "outline", "show", "refs", "q")
    INDEX_LINES = True
    FALLBACK_ENCODING = "utf-8"

    def line_definition(self, line: str, name: str) -> Optional[str]:
        """Return a kind for show when a key exists only in line search."""
        return None

    def classify(self, line: str, occurrence: Match[str]) -> str:
        """Classify a literal match for refs, including matches inside strings."""
        prefix = re.split(r"[;}]|(?<!\$)\{", line[:occurrence.start()])[-1]
        if REF_TEST.search(prefix) or REF_COMPARE.match(line, occurrence.end()):
            return "tested"
        if REF_SET.match(line, occurrence.end()) or prefix.rstrip().endswith(("++", "--")):
            return "set"
        return "used"


    def _keyword(self, line: str) -> Optional[Tuple[str, str]]:
        """Match a declaration after the optional leading modifiers."""
        parts = iter(line.split())
        keyword = next((word for word in parts if word not in self.MODIFIERS), "")
        for pattern in self.PATTERNS:
            if keyword == pattern.keyword:
                match = _WORD.match(next(parts, ""))
                if match:
                    return pattern.kind, match.group()
                break
        return None

    def parse(self, source: Source, options: Options = Options()) -> Result:
        """Match the first declaration on each unmasked line, after modifiers."""
        if not self.PATTERNS:
            return Result()
        clean = mask(source.text, self.SYNTAX)
        rows = []
        for n, line in enumerate(clean.split("\n"), 1):
            found = self._keyword(line)
            if found:
                rows.append(Definition(n, *found, line.strip()[:options.signature_limit]))
        return Result(tuple(rows))

    def extent(self, lines: Sequence[str], start: int, kind: str, cap: int) -> Optional[int]:
        """Return the inclusive last line of a bounded excerpt, or None on overflow."""
        text = "\n".join(lines[start - 1:start - 1 + cap + 1])
        first = lines[start - 1]
        if kind == "line":
            return start
        if kind == "file":
            return len(lines)
        if kind in ("class", "fn", "function", "method", "ctor"):
            masked = mask(text, self.SYNTAX)
            boundary = re.search(r"[{;]", masked)
            if not boundary or (boundary.start() > len(first) and not masked[len(first):boundary.start()].strip()
                                and masked[len(first):boundary.start()].count("\n") > 1):
                return start
            if kind == "class" or boundary.group() == ";":
                return start + text.count("\n", 0, boundary.end())
            for opening, closing in braces(masked):
                if opening == boundary.start():
                    return start + text.count("\n", 0, closing)
            return None
        return start

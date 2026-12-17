"""Mask lexical spans while retaining offsets in the original Unicode text."""
from functools import lru_cache
import re
from typing import Iterator, List, NamedTuple, Optional, Tuple


class Block(NamedTuple):
    """A block comment and whether it can contain another of the same kind."""
    start: str
    end: str
    nested: bool = False


class Quote(NamedTuple):
    """A symmetric delimiter with an optional escape and line continuation."""
    mark: str
    escape: str = "\\"
    multiline: bool = False


class Syntax(NamedTuple):
    """Literal comment and string markers. Empty tuples disable the construct."""
    lines: Tuple[str, ...] = ()
    blocks: Tuple[Block, ...] = ()
    quotes: Tuple[Quote, ...] = ()
    hash_strings: bool = False
    char_literals: bool = False


class Span(NamedTuple):
    """Half-open offsets of one string or outer comment."""
    start: int
    end: int
    kind: str


@lru_cache(maxsize=128)
def _tokens(syntax):
    """Compile a fixed set of alternatives once per syntax, longest first."""
    markers = {token: None for token in syntax.lines}
    markers.update((b.start, b) for b in syntax.blocks)
    markers.update((q.mark, q) for q in syntax.quotes)
    if "" in markers or any(not b.end for b in syntax.blocks):
        raise ValueError("empty delimiter")
    if len(markers) != len(syntax.lines) + len(syntax.blocks) + len(syntax.quotes):
        raise ValueError("duplicate delimiter")
    parts = []
    if syntax.hash_strings:
        parts.append(r'(?<!\w)[bc]?r(?P<hashes>#{0,255})"')
    if syntax.char_literals:
        parts.append(r"'(?:\\[^\r\n]|[^\\'\r\n])'")
    parts.extend(re.escape(m) for m in sorted(markers, key=len, reverse=True))
    return re.compile("|".join(parts) or r"(?!)"), markers


@lru_cache(maxsize=128)
def _boundary(rule):
    """Only the current construct's own delimiters are active inside it."""
    if isinstance(rule, Block):
        tokens = [rule.end] + ([rule.start] if rule.nested else [])
    else:
        tokens = [rule.mark, rule.escape] + ([] if rule.multiline else ["\r", "\n"])
    return re.compile("|".join(re.escape(t) for t in tokens if t))


def _end(text, pos, rule):
    """Consume one comment or string. An unterminated block runs to EOF."""
    if rule is None:
        newline = _newline.search(text, pos)
        return newline.start() if newline else len(text)
    boundary = _boundary(rule)
    depth = 1
    while pos < len(text):
        match = boundary.search(text, pos)
        if not match:
            break
        pos = match.end()
        token = match.group()
        if isinstance(rule, Block):
            depth += -1 if token == rule.end else 1
            if not depth:
                return pos
        elif token == rule.mark:
            return pos
        elif token == rule.escape:
            pos += 2 if text.startswith("\r\n", pos) else 1
        else:
            return match.start()
    return len(text)


_newline = re.compile(r"[\r\n]")
_runs = re.compile(r"[^\r\n]+")


def spans(text: str, syntax: Syntax) -> Iterator[Span]:
    """Yield disjoint outer spans in order, without copying the remaining input."""
    start, markers = _tokens(syntax)
    pos = 0
    while pos < len(text):
        match = start.search(text, pos)
        if not match:
            return
        token = match.group()
        if syntax.hash_strings and match["hashes"] is not None:
            close = '"' + match["hashes"]
            end = text.find(close, match.end())
            pos = len(text) if end < 0 else end + len(close)
            kind = "string"
        elif token not in markers:
            pos, kind = match.end(), "string"
        else:
            rule = markers[token]
            pos = _end(text, match.end(), rule)
            kind = "string" if isinstance(rule, Quote) else "comment"
        yield Span(match.start(), pos, kind)


def mask(text: str, syntax: Syntax, comments: Optional[List[Tuple[int, int, str]]] = None) -> str:
    """Blank strings and comments, keeping every CR and LF at its original offset."""
    pieces = []
    pos = 0
    for span in spans(text, syntax):
        if comments is not None and span.kind == "comment":
            comments.append((span.start, span.end, text[span.start:span.end]))
        pieces.append(text[pos:span.start])
        if _newline.search(text, span.start, span.end):
            pieces.append(_runs.sub(lambda m: " " * (m.end() - m.start()), text[span.start:span.end]))
        else:
            pieces.append(" " * (span.end - span.start))
        pos = span.end
    pieces.append(text[pos:])
    return "".join(pieces)


def braces(masked: str) -> Iterator[Tuple[int, int]]:
    """Yield matching brace offsets in closing order. Ignore unmatched braces."""
    stack = []
    for token in re.finditer(r"[{}]", masked):
        if token.group() == "{":
            stack.append(token.start())
        elif stack:
            yield stack.pop(), token.start()


C_STYLE = Syntax(("//",), (Block("/*", "*/"),), (Quote('"'), Quote("'")))

TRIPLE_QUOTES = Syntax(("//",), (Block("/*", "*/", True),),
                       (Quote('"""', multiline=True), Quote('"'), Quote("'")))

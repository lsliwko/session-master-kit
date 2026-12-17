"""Build keyword readers from literal declarations."""
import re

from .base import Pattern, Reader
from .scan import Block, Quote, Syntax


def _strings(items, field):
    """Accept a list of bounded non-empty tokens."""
    if not isinstance(items, list) or len(items) > 64 or not all(
            isinstance(s, str) and 0 < len(s) <= 64 and "\n" not in s and "\r" not in s for s in items):
        raise ValueError("expected a list of short nonempty tokens in " + field)
    return tuple(items)


def declared(entry: dict) -> Reader:
    """Construct a pattern reader from plain values. No user code or regex runs."""
    fields = {"name", "label", "extensions", "filenames", "lines", "blocks", "quotes", "modifiers", "patterns", "syntax", "supports"}
    if not isinstance(entry, dict) or set(entry) - fields:
        raise ValueError("invalid entry or unknown reader field")
    syntax = entry.get("syntax", {})
    if not isinstance(syntax, dict) or set(syntax) - {"lines", "quotes", "blocks"}:
        raise ValueError("invalid syntax")
    entry = dict(entry, **syntax)
    reader = Reader()
    if "supports" in entry and set(_strings(entry["supports"], "supports")) != set(reader.SUPPORTS):
        raise ValueError("pattern readers support def, outline, show, refs and q")
    reader.NAME = entry.get("name")
    if not isinstance(reader.NAME, str) or not re.fullmatch("[a-z][a-z0-9]*", reader.NAME):
        raise ValueError("invalid reader name")
    reader.LABEL = _strings([entry.get("label", reader.NAME)], "label")[0]
    reader.EXTENSIONS = _strings(entry.get("extensions", []), "extensions")
    reader.FILENAMES = _strings(entry.get("filenames", []), "filenames")
    if not (reader.EXTENSIONS or reader.FILENAMES) or not all(
            re.fullmatch(r"\.[\w+-]+", s) for s in reader.EXTENSIONS) or any(
                "/" in s or "\\" in s for s in reader.FILENAMES):
        raise ValueError("expected extensions or filenames")
    reader.MODIFIERS = _strings(entry.get("modifiers", []), "modifiers")
    lines = _strings(entry.get("lines", []), "lines")
    quotes = tuple(Quote(s) for s in _strings(entry.get("quotes", []), "quotes"))
    blocks = []
    items = entry.get("blocks", [])
    if not isinstance(items, list) or len(items) > 64:
        raise ValueError("invalid blocks list")
    for pair in items:
        if len(_strings(pair, "blocks")) != 2:
            raise ValueError("expected [start, end] in blocks")
        blocks.append(Block(*pair))
    markers = lines + tuple(q.mark for q in quotes) + tuple(b.start for b in blocks)
    if len(set(markers)) != len(markers):
        raise ValueError("duplicate opening marker")
    reader.SYNTAX = Syntax(lines, tuple(blocks), quotes)
    patterns = entry.get("patterns")
    if not isinstance(patterns, dict) or not patterns or not all(
            isinstance(s, str) and re.fullmatch(r"[a-zA-Z]\w*", s)
            for s in (*patterns.keys(), *patterns.values())):
        raise ValueError("expected patterns mapping keywords to kinds")
    reader.PATTERNS = tuple(Pattern(k, v) for k, v in patterns.items())
    return reader

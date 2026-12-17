"""Fallback for explicitly selected files with no registered syntax."""
from .base import Pattern
from .line import LineReader


class GenericReader(LineReader):
    """Read common declaration keywords and calls."""
    NAME, LABEL = "generic", "Generic"
    MODIFIERS = ("export", "public", "private", "async", "static", "default")
    PATTERNS = tuple(Pattern(k, "class") for k in ("class", "interface", "struct", "trait", "enum", "object"))
    PATTERNS += tuple(Pattern(k, "function") for k in ("function", "func", "fn", "fun", "def"))


READER = GenericReader()

"""Rust item declarations."""
from .base import Pattern
from .line import LineReader
from .scan import Block, Quote, Syntax


class RustReader(LineReader):
    """Recognize common Rust items without invoking a compiler."""
    NAME, LABEL, EXTENSIONS = "rust", "Rust", (".rs",)
    SYNTAX = Syntax(("//",), (Block("/*", "*/", True),), (Quote('"', multiline=True),),
                    hash_strings=True, char_literals=True)
    MODIFIERS = ("pub", "pub(crate)", "async", "unsafe", "const", "extern")
    PATTERNS = (Pattern("fn", "function"), Pattern("struct", "struct"),
                Pattern("trait", "trait"), Pattern("enum", "enum"), Pattern("mod", "module"))


READER = RustReader()

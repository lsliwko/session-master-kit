"""Haskell declarations."""
from typing import Iterable, Tuple
import re
from .scan import Block, Quote, Syntax
from .base import Pattern
from .base import Reader
from .line import LineReader


class HaskellReader(LineReader):
    """Identify Haskell declarations in source order."""
    NAME, LABEL = 'haskell', 'Haskell'
    EXTENSIONS = ('.hs',)
    SYNTAX = Syntax(("--",), (Block("{-", "-}", True),), (Quote('"'),), char_literals=True)
    PATTERNS = (
        Pattern('data', 'type'),
        Pattern('newtype', 'type'),
        Pattern('type', 'type'),
        Pattern('class', 'class'),
        Pattern('module', 'module'),
    )
    RULES = (
        ("function", re.compile(r"""([a-z_][\w']*)\s*::""")),
    )
    SUPPORTS = Reader.SUPPORTS

    def declarations(self, line: str, original: str) -> Iterable[Tuple[str, str]]:
        """Include bindings without a type signature."""
        matches = list(super().declarations(line, original))
        if matches:
            yield from matches
        elif "=" in line:
            name = re.match(r"([a-z_][\w']*)\b", line)
            if name and name.group(1) not in ("let", "where", "import"):
                yield "function", name.group(1)


READER = HaskellReader()

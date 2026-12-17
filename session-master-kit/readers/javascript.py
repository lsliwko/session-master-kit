"""JavaScript declarations."""
from typing import Iterable, Tuple
import re
from .scan import Block, Quote, Syntax
from .base import Pattern
from .line import LineReader


class JavascriptReader(LineReader):
    """Identify JavaScript declarations in source order."""
    NAME, LABEL = 'javascript', 'JavaScript'
    EXTENSIONS = ('.js', '.mjs', '.cjs', '.jsx')
    SYNTAX = Syntax(("//",), (Block("/*", "*/"),), (Quote('"', multiline=True), Quote("'"), Quote('`', multiline=True)))
    MODIFIERS = ('export', 'default', 'declare', 'abstract')
    PATTERNS = (
        Pattern('class', 'class'),
        Pattern('interface', 'class'),
        Pattern('type', 'type'),
        Pattern('enum', 'enum'),
    )
    RULES = (
        ("function", re.compile(r"""(?:export\s+)?(?:default\s+)?(?:async\s+)?function\*?\s+([\w$]+)""")),
    )

    def declarations(self, line: str, original: str) -> Iterable[Tuple[str, str]]:
        """Detect named arrow functions without scanning nested type syntax."""
        match = re.match(r"(?:export\s+)?(?:const|let|var)\s+([\w$]+)", line)
        if match:
            value = line.partition("=")[2].lstrip()
            if "=>" in value or value.startswith(("function", "async function")):
                yield "function", match.group(1)
        else:
            yield from super().declarations(line, original)


READER = JavascriptReader()

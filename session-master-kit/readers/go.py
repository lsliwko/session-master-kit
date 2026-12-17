"""Go declarations."""
import re
from .scan import Block, Quote, Syntax
from .base import Pattern
from .line import LineReader


class GoReader(LineReader):
    """Identify Go declarations in source order."""
    NAME, LABEL = 'go', 'Go'
    EXTENSIONS = ('.go',)
    SYNTAX = Syntax(("//",), (Block("/*", "*/"),), (Quote('"', multiline=True), Quote("'"), Quote('`', multiline=True)))
    PATTERNS = (
        Pattern('type', 'class'),
    )
    RULES = (
        ("function", re.compile(r"""func\s+(?:\([^)]*\)\s*)?(\w+)\s*(?:\[|\()""")),
    )


READER = GoReader()

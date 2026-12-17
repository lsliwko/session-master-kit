"""Ruby declarations."""
import re
from .scan import Quote, Syntax
from .base import Pattern
from .line import LineReader


class RubyReader(LineReader):
    """Identify Ruby declarations in source order."""
    NAME, LABEL = 'ruby', 'Ruby'
    EXTENSIONS = ('.rb',)
    SYNTAX = Syntax(("#",), quotes=(Quote('"'), Quote("'")))
    PATTERNS = (
        Pattern('class', 'class'),
        Pattern('module', 'module'),
    )
    RULES = (
        ("method", re.compile(r"""def\s+(?:self\.)?([\w!?]+)""")),
    )


READER = RubyReader()

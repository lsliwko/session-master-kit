"""Perl declarations."""
from .scan import Quote, Syntax
from .base import Pattern
from .line import LineReader


class PerlReader(LineReader):
    """Identify Perl declarations in source order."""
    NAME, LABEL = 'perl', 'Perl'
    EXTENSIONS = ('.pl', '.pm')
    SYNTAX = Syntax(("#",), quotes=(Quote('"'), Quote("'")))
    PATTERNS = (
        Pattern('sub', 'function'),
        Pattern('package', 'module'),
    )


READER = PerlReader()

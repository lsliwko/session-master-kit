"""Scala declarations."""
from .base import Pattern
from .line import LineReader
from .scan import TRIPLE_QUOTES


class ScalaReader(LineReader):
    """Identify Scala declarations in source order."""
    NAME, LABEL = 'scala', 'Scala'
    SYNTAX = TRIPLE_QUOTES
    EXTENSIONS = ('.scala',)
    MODIFIERS = ('case', 'abstract', 'final', 'implicit', 'inline', 'override', 'private', 'protected', 'sealed', 'lazy', 'open')
    PATTERNS = (
        Pattern('class', 'class'),
        Pattern('object', 'class'),
        Pattern('trait', 'class'),
        Pattern('def', 'method'),
        Pattern('enum', 'enum'),
    )


READER = ScalaReader()

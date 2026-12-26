"""Kotlin declarations."""
from .base import Pattern
from .line import LineReader
from .scan import TRIPLE_QUOTES


class KotlinReader(LineReader):
    """Identify Kotlin declarations in source order."""
    NAME, LABEL = 'kotlin', 'Kotlin'
    SYNTAX = TRIPLE_QUOTES
    METHOD_REFS = True
    EXTENSIONS = ('.kt', '.kts')
    MODIFIERS = ('internal', 'open', 'abstract', 'data', 'sealed', 'enum', 'inline', 'suspend', 'override', 'private', 'protected', 'public', 'actual', 'expect')
    PATTERNS = (
        Pattern('class', 'class'),
        Pattern('interface', 'class'),
        Pattern('object', 'class'),
        Pattern('fun', 'function'),
        Pattern('typealias', 'type'),
    )


READER = KotlinReader()

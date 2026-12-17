"""Groovy declarations."""
from .base import Pattern
from .line import LineReader
from .scan import TRIPLE_QUOTES


class GroovyReader(LineReader):
    """Identify Groovy declarations in source order."""
    NAME, LABEL = 'groovy', 'Groovy'
    SYNTAX = TRIPLE_QUOTES
    EXTENSIONS = ('.groovy',)
    MODIFIERS = ('final', 'static', 'private', 'protected', 'public', 'abstract')
    PATTERNS = (
        Pattern('class', 'class'),
        Pattern('interface', 'class'),
        Pattern('trait', 'class'),
        Pattern('def', 'method'),
    )


READER = GroovyReader()

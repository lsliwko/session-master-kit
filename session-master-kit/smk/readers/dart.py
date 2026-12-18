"""Dart declarations."""
import re
from .base import Pattern
from .line import LineReader
from .scan import TRIPLE_QUOTES


class DartReader(LineReader):
    """Identify Dart declarations in source order."""
    NAME, LABEL = 'dart', 'Dart'
    SYNTAX = TRIPLE_QUOTES
    EXTENSIONS = ('.dart',)
    MODIFIERS = ('abstract', 'final', 'sealed', 'base')
    PATTERNS = (
        Pattern('class', 'class'),
        Pattern('enum', 'enum'),
        Pattern('mixin', 'class'),
        Pattern('extension', 'class'),
    )
    RULES = (
        ("function", re.compile(r"""(?!(?:return|if|while|for)\b)[\w<>?]+\s+(\w+)\s*\(""")),
    )


READER = DartReader()

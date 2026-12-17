"""PHP declarations."""
from .scan import Block, Quote, Syntax
from .base import Pattern
from .line import LineReader


class PhpReader(LineReader):
    """Identify PHP declarations in source order."""
    NAME, LABEL = 'php', 'PHP'
    EXTENSIONS = ('.php',)
    SYNTAX = Syntax(("//", "#"), (Block("/*", "*/"),), (Quote('"', multiline=True), Quote("'"), Quote('`', multiline=True)))
    MODIFIERS = ('final', 'abstract', 'static', 'public', 'private', 'protected')
    PATTERNS = (
        Pattern('function', 'function'),
        Pattern('class', 'class'),
        Pattern('interface', 'class'),
        Pattern('trait', 'class'),
        Pattern('enum', 'enum'),
    )


READER = PhpReader()

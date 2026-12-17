"""Swift declarations."""
from .base import Pattern
from .line import LineReader
from .scan import TRIPLE_QUOTES


class SwiftReader(LineReader):
    """Identify Swift declarations in source order."""
    NAME, LABEL = 'swift', 'Swift'
    SYNTAX = TRIPLE_QUOTES
    EXTENSIONS = ('.swift',)
    MODIFIERS = ('open', 'private', 'public', 'final', 'static', 'override', 'internal', 'fileprivate', 'mutating')
    PATTERNS = (
        Pattern('class', 'class'),
        Pattern('struct', 'struct'),
        Pattern('enum', 'enum'),
        Pattern('protocol', 'interface'),
        Pattern('func', 'function'),
        Pattern('extension', 'class'),
    )


READER = SwiftReader()

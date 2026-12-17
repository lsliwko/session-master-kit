"""C declarations."""
from .cfamily import CFamilyReader


class CReader(CFamilyReader):
    """Identify C declarations in source order."""
    NAME, LABEL = 'c', 'C'
    EXTENSIONS = ('.c', '.h')


READER = CReader()

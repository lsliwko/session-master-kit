"""R declarations."""
import re
from .scan import Quote, Syntax
from .line import LineReader


class RReader(LineReader):
    """Identify R declarations in source order."""
    NAME, LABEL = 'r', 'R'
    EXTENSIONS = ('.r',)
    SYNTAX = Syntax(("#",), quotes=(Quote('"'), Quote("'")))
    RULES = (
        ("function", re.compile(r"""([\w.]+)\s*(?:<-|=)\s*function\s*\(""")),
    )


READER = RReader()

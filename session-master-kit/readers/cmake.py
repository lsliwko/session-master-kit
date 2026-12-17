"""CMake declarations."""
import re
from .scan import Quote, Syntax
from .base import Reader
from .line import LineReader


class CmakeReader(LineReader):
    """Identify CMake declarations in source order."""
    NAME, LABEL = 'cmake', 'CMake'
    EXTENSIONS = ('.cmake',)
    FILENAMES = ('cmakelists.txt',)
    SYNTAX = Syntax(("#",), quotes=(Quote('"'), Quote("'")))
    RULES = (
        ("function", re.compile(r"""(?i)function\s*\(\s*([\w.-]+)""")),
        ("macro", re.compile(r"""(?i)macro\s*\(\s*([\w.-]+)""")),
        ("target", re.compile(r"""(?i)add_(?:library|executable|custom_target)\s*\(\s*([\w.-]+)""")),
    )
    SUPPORTS = Reader.SUPPORTS


READER = CmakeReader()

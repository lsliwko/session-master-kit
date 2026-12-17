"""Shell declarations."""
import re
from .scan import Quote, Syntax
from .line import LineReader


class ShellReader(LineReader):
    """Identify Shell declarations in source order."""
    NAME, LABEL = 'shell', 'Shell'
    EXTENSIONS = ('.sh', '.bash', '.zsh')
    SYNTAX = Syntax(("#",), quotes=(Quote('"', multiline=True), Quote("'", "", True)))
    RULES = (
        ("function", re.compile(r"""function\s+([\w.-]+)""")),
        ("function", re.compile(r"""([\w.-]+)\s*\(\s*\)\s*(?:\{|$)""")),
    )


READER = ShellReader()

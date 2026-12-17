"""PowerShell declarations."""
import re
from .scan import Block, Quote, Syntax
from .base import Reader
from .line import LineReader


class PowershellReader(LineReader):
    """Identify PowerShell declarations in source order."""
    NAME, LABEL = 'powershell', 'PowerShell'
    EXTENSIONS = ('.ps1', '.psm1')
    SYNTAX = Syntax(("#",), (Block("<#", "#>"),), (Quote('"', '`', True), Quote("'", "", True)))
    RULES = (
        ("function", re.compile(r"""(?i)(?:function|filter|workflow)\s+(?:[\w]+:)?([\w-]+)""")),
    )
    SUPPORTS = Reader.SUPPORTS


READER = PowershellReader()

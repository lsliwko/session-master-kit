"""Lua declarations."""
import re
from .scan import Block, Quote, Syntax
from .line import LineReader


class LuaReader(LineReader):
    """Identify Lua declarations in source order."""
    NAME, LABEL = 'lua', 'Lua'
    EXTENSIONS = ('.lua',)
    SYNTAX = Syntax(("--",), (Block("--[[", "]]"), Block("[[", "]]")), (Quote('"'), Quote("'")))
    RULES = (
        ("function", re.compile(r"""(?:local\s+)?function\s+([\w.:]+)\s*\(""")),
        ("function", re.compile(r"""(?:local\s+)?([\w.:]+)\s*=\s*function\s*\(""")),
    )


READER = LuaReader()

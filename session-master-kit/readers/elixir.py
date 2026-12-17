"""Elixir declarations."""
import re
from .scan import Quote, Syntax
from .base import Reader
from .line import LineReader


class ElixirReader(LineReader):
    """Identify Elixir declarations in source order."""
    NAME, LABEL = 'elixir', 'Elixir'
    EXTENSIONS = ('.ex', '.exs')
    SYNTAX = Syntax(("#",), quotes=(Quote('"'), Quote("'")))
    RULES = (
        ("module", re.compile(r"""defmodule\s+([\w.]+)""")),
        ("function", re.compile(r"""def(?:p|macro|macrop)?\s+([\w!?]+)""")),
    )
    SUPPORTS = Reader.SUPPORTS


READER = ElixirReader()

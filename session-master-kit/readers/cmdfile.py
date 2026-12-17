"""Batch declarations."""
import re
from .scan import Quote, Syntax
from .line import LineReader


class BatchReader(LineReader):
    """Identify Batch declarations in source order."""
    NAME, LABEL = "bat", 'Batch'
    EXTENSIONS = ('.bat', '.cmd')
    SYNTAX = Syntax(("::",), quotes=(Quote('"', "^"),))
    RULES = (
        ("label", re.compile(r""":([\w.-]+)\s*$""")),
    )


READER = BatchReader()

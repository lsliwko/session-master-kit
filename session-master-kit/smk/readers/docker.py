"""Dockerfile declarations."""
import re
from .scan import Quote, Syntax
from .base import Reader
from .line import LineReader


class DockerfileReader(LineReader):
    """Identify Dockerfile declarations in source order."""
    NAME, LABEL = "dockerfile", 'Dockerfile'
    FILENAMES = ('dockerfile',)
    SYNTAX = Syntax(("#",), quotes=(Quote('"'), Quote("'")))
    RULES = (
        ("stage", re.compile(r"""(?i)from\s+(?:--platform=\S+\s+)?\S+\s+as\s+([\w.-]+)""")),
    )
    SUPPORTS = Reader.SUPPORTS


READER = DockerfileReader()

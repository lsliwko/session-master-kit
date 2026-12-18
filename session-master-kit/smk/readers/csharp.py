"""CSharp declarations."""
from .cfamily import CFamilyReader


class CsharpReader(CFamilyReader):
    """Identify CSharp declarations in source order."""
    NAME, LABEL = 'csharp', 'C#'
    EXTENSIONS = ('.cs',)


READER = CsharpReader()

"""Cpp declarations."""
from .cfamily import CFamilyReader


class CppReader(CFamilyReader):
    """Identify Cpp declarations in source order."""
    NAME, LABEL = 'cpp', 'C++'
    EXTENSIONS = ('.cc', '.cpp', '.cxx', '.hpp', '.hh', '.hxx')


READER = CppReader()

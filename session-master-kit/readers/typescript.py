"""TypeScript declarations."""
from .javascript import JavascriptReader


class TypescriptReader(JavascriptReader):
    """Identify TypeScript declarations in source order."""
    NAME, LABEL = 'typescript', 'TypeScript'
    EXTENSIONS = ('.ts', '.tsx', '.mts', '.cts')


READER = TypescriptReader()

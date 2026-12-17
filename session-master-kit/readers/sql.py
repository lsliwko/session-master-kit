"""SQL declarations."""
from typing import Iterable, Tuple
import re
from .scan import Block, Quote, Syntax
from .line import LineReader


class SqlReader(LineReader):
    """Identify SQL declarations in source order."""
    NAME, LABEL = 'sql', 'SQL'
    EXTENSIONS = ('.sql',)
    SYNTAX = Syntax(("--",), (Block("/*", "*/", True),), (Quote("'", "", True), Quote('"', "", True), Quote("$$", "", True)))

    def declarations(self, line: str, original: str) -> Iterable[Tuple[str, str]]:
        """Read CREATE object names including a simple schema qualifier."""
        match = re.match(r"(?i)create\s+(?:or\s+replace\s+)?(?:temporary\s+|temp\s+|materialized\s+)?"
                         r"(table|view|procedure|function)\s+(?:if\s+not\s+exists\s+)?([\w.]+)", line)
        if match:
            yield match.group(1).lower(), match.group(2)


READER = SqlReader()

"""Common C-family declarations without a recursive type grammar."""
import re
from typing import Iterable, Tuple

from .line import LineReader
from .syntax import KEYWORDS

_TYPE = re.compile(r"\b(class|struct|interface|enum|record|union)\s+([A-Za-z_]\w*)")
_NAME = re.compile(r"[\w:~]+")
_CONTROL = KEYWORDS.difference("int long short byte char float double boolean void".split())


class CFamilyReader(LineReader):
    """Match a return type and name before the first parameter list."""

    def declarations(self, line: str, original: str) -> Iterable[Tuple[str, str]]:
        """Skip control flow and assignments, and recognize simple qualified names."""
        head, paren, tail = line.partition("(")
        match = _TYPE.search(head)
        if match:
            yield ("class" if match.group(1) in ("class", "interface", "record") else match.group(1)), match.group(2)
            return
        if not paren or "=" in head or head.startswith("#"):
            return
        words = _NAME.findall(head)
        if len(words) < 2 or words[0] in _CONTROL or words[-1] in _CONTROL:
            return
        if head.rstrip().endswith(words[-1]) and "." not in head:
            yield "function", words[-1].split("::")[-1]

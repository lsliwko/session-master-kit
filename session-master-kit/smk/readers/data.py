"""Structured entries and limits."""
import re
from .base import DataRow, Reader


class DataReader(Reader):
    """Store per-format limits on an instance."""
    ROLE = "data"

    def __init__(self, text_limit: int = 2500, value_limit: int = 400, depth: int = 6, entries: int = 400) -> None:
        """Bound text, scalar values and nested mappings."""
        self.text_limit = text_limit
        self.value_limit = value_limit
        self.depth = depth
        self.entries = entries


def entry(limit: int, line: int, format: str, kind: str, name: str, owner: str, signature: str, text: str) -> DataRow:
    """Collapse signature whitespace before applying the display limit."""
    return DataRow(line, format, kind, name, owner, re.sub(r"\s+", " ", signature).strip()[:limit], text)

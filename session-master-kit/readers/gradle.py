"""Gradle declarations."""
from typing import Iterable, Tuple
import re
from .line import LineReader


class GradleReader(LineReader):
    """Identify Gradle declarations in source order."""
    NAME, LABEL = 'gradle', 'Gradle'
    EXTENSIONS = ('.gradle',)

    def declarations(self, line: str, original: str) -> Iterable[Tuple[str, str]]:
        """Allow either literal task names or a quoted registration argument."""
        if line.startswith(("task ", "tasks.register", "tasks.create")):
            found = re.match(r"""(?:task\s+|tasks\.(?:register|create)\s*\(\s*["'])([\w.-]+)""", original)
            if found:
                yield "task", found.group(1)


READER = GradleReader()

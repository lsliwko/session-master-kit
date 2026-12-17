"""Literal Makefile targets."""
import re

from .base import Definition, Options, Reader, Result, Source
from .scan import Syntax, mask


class MakeReader(Reader):
    """Recognize multiple literal targets per rule, excluding recipes and variables."""
    NAME, LABEL, FILENAMES = "makefile", "Makefile", ("makefile",)
    SYNTAX = Syntax(lines=("#",))

    def parse(self, source: Source, options: Options = Options()) -> Result:
        """Skip recipe lines, continued values, assignments and define bodies."""
        rows, depth, continued = [], 0, False
        for n, line in enumerate(mask(source.text, self.SYNTAX).split("\n"), 1):
            skip, continued = continued, line.rstrip("\r").endswith("\\")
            if skip or line.startswith("\t"):
                continue
            if line.strip() == "endef":
                depth = max(0, depth - 1)
            if line.lstrip().startswith("define "):
                depth += 1
            left, colon, right = line.partition(":")
            if depth or not colon or right.startswith(("=", ":=", "::=")) or "=" in left:
                continue
            for name in left.split():
                if re.fullmatch(r"[\w./+-]+", name):
                    rows.append(Definition(n, "target", name, line.strip()[:options.signature_limit]))
        return Result(tuple(rows))


READER = MakeReader()

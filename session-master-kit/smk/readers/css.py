"""CSS class selectors."""
import re

from .base import Definition, Options, Reader, Result, Source
from .scan import Block, Quote, Syntax, mask


class CSSReader(Reader):
    """Recognize classes in selectors before an opening brace."""
    NAME, LABEL, EXTENSIONS = "css", "CSS", (".css",)
    SYNTAX = Syntax(blocks=(Block("/*", "*/"),), quotes=(Quote('"'), Quote("'")))

    def parse(self, source: Source, options: Options = Options()) -> Result:
        """Scan selector runs only, excluding declarations and URL bodies."""
        text = mask(source.text, self.SYNTAX)
        lines = source.text.split("\n")
        rows, start, offset, number = [], 0, 0, 1
        for boundary in re.finditer(r"[{};]", text):
            if boundary.group() == "{":
                for match in re.finditer(r"\.([a-zA-Z_-][\w-]*)", text[start:boundary.start()]):
                    pos = start + match.start()
                    number += text.count("\n", offset, pos)
                    offset = pos
                    rows.append(Definition(number, "class", match.group(1), lines[number - 1].strip()[:options.signature_limit]))
            start = boundary.end()
        return Result(tuple(rows))


READER = CSSReader()

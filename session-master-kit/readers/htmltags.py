"""HTML ids on start tags outside comments and raw script or style content."""
import re

from .base import Definition, Options, Reader, Result, Source
from .scan import Block, Quote, Syntax, mask


_VALUE = re.compile(r"""\s*(?:"([^"]+)"|'([^']+)'|([^\s"'<>]+))""")


class HTMLReader(Reader):
    """Match attributes in masked tags and read values at their original offsets."""
    NAME, LABEL, EXTENSIONS = "html", "HTML", (".html", ".htm")
    SYNTAX = Syntax(blocks=(Block("<!--", "-->"),), quotes=(Quote('"', "", True), Quote("'", "", True)))

    def parse(self, source: Source, options: Options = Options()) -> Result:
        """Index literal id attributes without matching text inside other attributes."""
        rows, offset, number, skip = [], 0, 1, ""
        lines = source.text.split("\n")
        text = mask(source.text, self.SYNTAX)
        for tag in re.finditer(r"<(/?)([A-Za-z][\w:-]*)(?:\s[^<>]*|/?)>", text):
            name = tag.group(2).lower()
            if tag.group(1):
                if skip == name:
                    skip = ""
                continue
            if skip:
                continue
            if name in ("script", "style"):
                skip = name
            for marker in re.finditer(r"(?i)\sid\s*=", tag.group()):
                pos = tag.start() + marker.end()
                value = _VALUE.match(source.text, pos, tag.end())
                if value:
                    number += text.count("\n", offset, pos)
                    offset = pos
                    key = next(x for x in value.groups() if x)
                    rows.append(Definition(number, "id", key, lines[number - 1].strip()[:options.signature_limit]))
        return Result(tuple(rows))


READER = HTMLReader()

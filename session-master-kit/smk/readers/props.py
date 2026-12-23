"""Properties entries."""
import re
from typing import Match, Optional, Sequence
from .base import Options, Result, Source, lines_to_lf
from .data import DataReader, entry

PROPERTIES_KEY = re.compile(r"\s*((?:\\.|[^=:\s\\])+)\s*(?:[=:\s])")


class PropertiesReader(DataReader):
    """Read Properties entries."""
    NAME, LABEL = "properties", "Properties"
    EXTENSIONS = ('.properties',)
    FALLBACK_ENCODING = "cp1252"

    def line_definition(self, line: str, name: str) -> Optional[str]:
        """Identify exact properties keys in show when data indexing is off."""
        key = PROPERTIES_KEY.match(line)
        return "props" if key and key.group(1) == name else None

    def classify(self, line: str, occurrence: Match[str]) -> str:
        """Only the occurrence before the separator defines the key in refs."""
        key = PROPERTIES_KEY.match(line)
        if key and key.start(1) == occurrence.start() and key.group(1) == occurrence.group():
            return "defined"
        return super().classify(line, occurrence)

    def extent(self, lines: Sequence[str], start: int, kind: str, cap: int) -> Optional[int]:
        """Follow continuation lines up to the excerpt cap."""
        for i, line in enumerate(lines[start - 1:start - 1 + cap + 1], start):
            if (len(line) - len(line.rstrip("\\"))) % 2 == 0:
                return i
        return None

    def parse(self, source: Source, options: Options = Options()) -> Result:
        """One entry per key of a .properties file (decoded as ISO-8859-1, `\\uXXXX` escapes and continuation lines handled)."""
        rel, limit = source.path, options.signature_limit
        text = lines_to_lf(source.raw.decode("latin-1")) if source.raw else source.text

        stem = rel.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        lines = text.split("\n")
        out, i = [], 0
        while i < len(lines):
            ln = lines[i].rstrip("\r")
            if ln.strip() and ln.lstrip()[0] not in "#!" and ("=" in ln or ":" in ln):
                m = re.match(r"\s*((?:\\.|[^=:\s\\])+)\s*[=:\s]\s*(.*)$", ln)
                if m:
                    key, val, start = m.group(1), m.group(2), i + 1
                    while val.endswith("\\") and not val.endswith("\\\\") and i + 1 < len(lines):
                        i += 1
                        val = val[:-1] + lines[i].strip().rstrip("\r")
                    val = re.sub(r"\\u([0-9a-fA-F]{4})", lambda x: chr(int(x.group(1), 16)), val).replace("\\n", " ")
                    out.append(entry(limit, start, "props", "props", key, stem, "%s = %s" % (key, val), val[:self.text_limit]))
            i += 1
        return Result(data=tuple(out))


READER = PropertiesReader()

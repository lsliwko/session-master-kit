"""JSON entries."""
import re
from .base import Options, Result, Source
from .data import DataReader, entry
import json
from .mapping import _flatten, _locator

from .scan import Block, Quote, Syntax, spans


_JSON5 = Syntax(("//",), (Block("/*", "*/"),), (Quote('"'),))


def _strip_json5(text):
    """Normalize only unquoted runs. Comments retain their newline count."""
    pos = 0
    plain, output = [], []

    def flush():
        """Normalize one contiguous run outside strings."""
        part = re.sub(r",(\s*[}\]])", r"\1", "".join(plain))
        output.append(re.sub(r"([{,]\s*)([A-Za-z_$][\w$]*)(\s*:)", r'\1"\2"\3', part))
        plain.clear()

    for token in spans(text, _JSON5):
        plain.append(text[pos:token.start])
        if token.kind == "string":
            flush()
            output.append(text[token.start:token.end])
        else:
            plain.append(" " + "\n" * text.count("\n", token.start, token.end))
        pos = token.end
    plain.append(text[pos:])
    flush()
    return "".join(output)


class JSONReader(DataReader):
    """Read JSON entries."""
    NAME, LABEL = "json", "JSON"
    EXTENSIONS = ('.json', '.json5')

    def parse(self, source: Source, options: Options = Options()) -> Result:
        """Flattened entries of a JSON / JSON5 file (dotted path, scalar value); raises ValueError when it cannot be read."""
        rel, limit = source.path, options.signature_limit

        text = source.text
        obj = json.loads(_strip_json5(text) if rel.lower().endswith(".json5") else text)
        out = []
        _flatten(self, limit, obj, _locator(text), "json", out)
        return Result(data=tuple(out))


READER = JSONReader()

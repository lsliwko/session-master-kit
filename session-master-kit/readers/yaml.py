"""YAML entries."""
import re
from .base import Options, Result, Source
from .data import DataReader, entry
from .mapping import _flatten, _locator


class YAMLReader(DataReader):
    """Read YAML entries."""
    NAME, LABEL = "yaml", "YAML"
    EXTENSIONS = ('.yaml', '.yml')

    def parse(self, source: Source, options: Options = Options()) -> Result:
        """Small indentation-based YAML reader (mappings, `- ` lists, scalars; no anchors/flow/multiline); entries like JSON."""
        limit = options.signature_limit

        text = source.text
        root = {}
        stack = [(-1, None, root)]  # (indent, key, container)
        lines = text.split("\n")
        following, next_line = [""] * len(lines), ""
        for i in range(len(lines) - 1, -1, -1):
            following[i] = next_line
            if lines[i].strip() and not lines[i].lstrip().startswith("#"):
                next_line = lines[i]
        for li, ln in enumerate(lines):
            s = re.sub(r"\s+#.*$", "", ln.rstrip("\r"))
            if not s.strip() or s.lstrip().startswith("#") or s.strip() in ("---", "..."):
                continue
            ind = len(s) - len(s.lstrip())
            body = s.strip()
            while len(stack) > 1 and stack[-1][0] >= ind:
                stack.pop()
            parent = stack[-1][2]
            if body.startswith("- "):
                item = body[2:].strip()
                if not isinstance(parent, list):
                    continue
                m = re.match(r"([\w.\-/$]+):\s*(.*)$", item)
                if m:
                    d = {m.group(1): m.group(2).strip("'\"")} if m.group(2) else {}
                    parent.append(d)
                    stack.append((ind, None, d))
                else:
                    parent.append(item.strip("'\""))
                continue
            m = re.match(r"([\w.\-/$ ]+?):\s*(.*)$", body)
            if not m or not isinstance(parent, dict):
                continue
            k, v = m.group(1), m.group(2)
            if v == "":
                nxt = following[li]
                child = [] if nxt.strip().startswith("- ") else {}
                parent[k] = child
                stack.append((ind, k, child))
            else:
                parent[k] = v.strip("'\"")
        out = []
        _flatten(self, limit, root, _locator(text), "yaml", out)
        return Result(data=tuple(out))


READER = YAMLReader()

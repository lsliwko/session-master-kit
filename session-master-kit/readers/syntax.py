"""Declaration and signature helpers."""
import re

KEYWORDS = set("if for while switch catch synchronized return new throw else do try finally assert super this case instanceof sizeof "
               "int long short byte char float double boolean void".split())
DELIM = re.compile(r"[{};]")
CALL_RE = re.compile(r"(?<![\w$])([A-Za-z_]\w*)\s*\(")
TYPE_RE = re.compile(r"\b([A-Z]\w*)\s*\.\s*TYPE\b")
QUAL_RE = re.compile(r"(?<![\w.$])([A-Z][A-Za-z0-9]+)\s*\.\s*[A-Za-z_]")
NEW_RE = re.compile(r"\bnew\s+([A-Z]\w*)")


def doc_text(t):
    """First sentence (at most 200 characters) of a doc comment, without comment markers, tags and HTML."""
    t = re.sub(r"^/\*+|\*+/$", "", t.strip())
    t = re.sub(r"(?m)^\s*(//+|\*+)", "", t)
    t = re.sub(r"\{@\w+\s+([^}]*)\}", r"\1", t)
    t = re.sub(r"<[^>]+>", " ", t)
    lines = [l.strip() for l in t.split("\n")]
    out = []
    for l in lines:
        if l.startswith("@") or not l:
            if out:
                break
            continue
        out.append(l)
        if l.endswith("."):
            break
    return re.sub(r"\s+", " ", " ".join(out))[:200]


def short(t):
    """Squeeze whitespace, drop annotations and cut a signature to 170 characters."""
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"@\w+(\([^)]*\))?\s*", "", t)
    return t[:170]


def simple_types(s):
    """Split a comma-separated type list at the top level (commas inside `<...>` are kept)."""
    out = []
    depth = 0
    cur = ""
    for ch in s:
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
        elif ch == "," and depth == 0:
            out.append(cur)
            cur = ""
        elif depth == 0:
            cur += ch
    out.append(cur)
    return [x.strip().split(".")[-1] for x in out if x.strip()]

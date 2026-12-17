"""Markdown headings and bounded chunks."""
import re
from .base import Chunk, Options, Reader, Result, Source


def _chunks(source, size):
    """Split at headings outside fenced code."""
    lines = source.text.split("\n")
    stack = []  # (level, title)
    cur_start, cur_head, buf = 1, source.path.rsplit("/", 1)[-1], []
    in_code = False
    out = []

    def flush(end):
        """Close the section being collected at line END and add its chunks to the output."""
        txt = "\n".join(buf).strip("\n")
        if txt.strip():
            out.extend(_pieces(size, cur_start, end, cur_head, txt))

    for i, ln in enumerate(lines, 1):
        if ln.lstrip().startswith("```"):
            in_code = not in_code
        m = None if in_code else re.match(r"^(#{1,6})\s+(.*\S)\s*$", ln)
        if m:
            flush(i - 1)
            lvl = len(m.group(1))
            while stack and stack[-1][0] >= lvl:
                stack.pop()
            stack.append((lvl, m.group(2)))
            cur_head = " > ".join(t for _, t in stack)
            cur_start, buf = i, [ln]
        else:
            buf.append(ln)
    flush(len(lines))
    return out


def _pieces(size, l1, l2, head, txt):
    """Split one section into chunks of about size bytes (at blank lines when possible); returns (l1, l2, heading, text) tuples."""
    if len(txt) <= size * 1.4:
        return [Chunk(l1, l2, head, txt)]
    res, cur, cur_len, start = [], [], 0, l1
    for k, ln in enumerate(txt.split("\n")):
        cur.append(ln)
        cur_len += len(ln) + 1
        if cur_len >= size and (ln.strip() == "" or cur_len >= size * 1.4):
            res.append(Chunk(start, l1 + k, head, "\n".join(cur)))
            start, cur, cur_len = l1 + k + 1, [], 0
    if "".join(cur).strip():
        res.append(Chunk(start, l2, head, "\n".join(cur)))
    return res


class MarkdownReader(Reader):
    """Read headings and preserve the line range of each chunk."""
    NAME, LABEL, ROLE = "markdown", "Markdown", "document"
    FILENAMES = ("README.md",)
    EXTENSIONS = (".md",)
    SUPPORTS = ("section", "toc", "q")
    GLOBS = ("README.md", "docs/**/*.md")

    def __init__(self, size: int = 1500) -> None:
        """Set the soft character limit per chunk."""
        self.size = size

    def parse(self, source: Source, options: Options = Options()) -> Result:
        """Return document chunks for this source."""
        return Result(chunks=tuple(_chunks(source, self.size)))


READER = MarkdownReader()

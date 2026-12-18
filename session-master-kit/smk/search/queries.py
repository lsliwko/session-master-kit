"""Bounded search arguments shared by the CLI and snapshot workers."""
import datetime
import re


MAX_QUERY_LENGTH = 512
MAX_LIMIT = 100
QUERY_OPS = {"code": ("q", "def", "outline", "callers", "callees", "uses", "hier", "show", "refs", "writers", "local"),
             "docs": ("q", "section", "toc", "tool", "usage", "decision", "local")}


def text(value):
    """Require a nonempty, bounded query string."""
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_QUERY_LENGTH or "\0" in value:
        raise ValueError(f"expected 1-{MAX_QUERY_LENGTH} characters")
    return value


def relative(value):
    """Reject absolute and parent paths before looking up a project file."""
    if text(value).startswith("/") or ".." in value.split("/") or "\\" in value or ":" in value:
        raise ValueError("expected a relative project path with forward slashes")
    return value


def adapter(value):
    """Validate a symbolic query name. Source paths come exclusively from configuration."""
    if not isinstance(value, str) or not re.fullmatch("[a-z][a-z0-9_-]{0,31}", value):
        raise ValueError("invalid adapter name")
    return value


def date(value):
    """Accept an ISO calendar date."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", value):
        raise ValueError("expected YYYY-MM-DD")
    return datetime.date.fromisoformat(value).isoformat()


def limit(value):
    """Parse a bounded CLI or HTTP result limit."""
    if isinstance(value, str) and re.fullmatch("[0-9]{1,3}", value):
        value = int(value)
    if type(value) is not int or not 1 <= value <= MAX_LIMIT:
        raise ValueError(f"limit must be 1-{MAX_LIMIT}")
    return value


def add(parsers, op, handler, default):
    """Register a bounded operation with the same switches for CLI and worker dispatch."""
    p = parsers.add_parser(op, allow_abbrev=False)
    if op == "local":
        p.add_argument("adapter", type=adapter)
    if op == "decision":
        p.add_argument("--since", type=date)
    if op == "writers":
        p.add_argument("--no-init", action="store_true")
    p.add_argument("query", type=relative if op in ("toc", "usage") else text)
    p.add_argument("-n", "-k", type=limit, default=default)
    p.set_defaults(f=handler)

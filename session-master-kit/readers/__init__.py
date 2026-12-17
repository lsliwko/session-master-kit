"""Ordered built-ins and project-local reader lookup."""
from typing import Iterable, Iterator, Optional, Tuple

from .declared import declared

from . import java, python, generic, plain, markup, props, jsondata, yaml, markdown
from . import (rust, c, cpp, scala, haskell, kotlin, csharp,
               go, javascript, typescript, php, ruby, swift, dart,
               lua, perl, r, groovy, elixir, shell, cmdfile,
               powershell, sql, make, cmake, docker, gradle, terraform,
               protobuf, graphql, htmltags, css)
from .base import (Chunk, DataRow, Definition, Hierarchy, Options, Pattern, Reader,
                   Reference, Result, Source)
from .scan import Block, Quote, Syntax

READERS = (
    java.READER,
    python.READER,
    generic.READER,
    plain.READER,
    markup.READER,
    props.READER,
    jsondata.READER,
    yaml.READER,
    markdown.READER,
    rust.READER,
    c.READER,
    cpp.READER,
    scala.READER,
    haskell.READER,
    kotlin.READER,
    csharp.READER,
    go.READER,
    javascript.READER,
    typescript.READER,
    php.READER,
    ruby.READER,
    swift.READER,
    dart.READER,
    lua.READER,
    perl.READER,
    r.READER,
    groovy.READER,
    elixir.READER,
    shell.READER,
    cmdfile.READER,
    powershell.READER,
    sql.READER,
    make.READER,
    cmake.READER,
    docker.READER,
    gradle.READER,
    terraform.READER,
    protobuf.READER,
    graphql.READER,
    htmltags.READER,
    css.READER,
)


class Registry:
    """Build lookup tables once per project. Reject ambiguous selectors."""
    def __init__(self, readers: Iterable[Reader] = READERS) -> None:
        """Build case-insensitive maps once, preserving registration order."""
        self._by_name, self._files, self._extensions = {}, {}, {}
        for reader in readers:
            for table, keys in ((self._by_name, (reader.NAME,)), (self._files, reader.FILENAMES),
                                (self._extensions, reader.EXTENSIONS)):
                for key in keys:
                    if key.lower() in table:
                        raise ValueError("duplicate reader selector " + key)
                    table[key.lower()] = reader
        self.extensions = frozenset(key for key, r in self._extensions.items() if r.ROLE != "document")
        self.filenames = frozenset(key for key, r in self._files.items() if r.ROLE != "document")

    def source(self, path: str) -> Reader:
        """Use the generic reader for an explicitly selected unknown suffix."""
        reader = self.reader_for(path)
        return reader if reader and reader.ROLE != "document" else self._by_name["generic"]

    def entries(self, path: str) -> Reader:
        """Select structured extraction for an explicit data path."""
        candidate = self.reader_for(path)
        return candidate if candidate and candidate.ROLE == "data" else self._by_name["yaml"]

    def iter_readers(self) -> Iterator[Reader]:
        """Return registered readers in declaration order."""
        return iter(self._by_name.values())

    def get_reader(self, name: str) -> Optional[Reader]:
        """Look up an id ignoring case and surrounding space. Unknown ids yield None."""
        return self._by_name.get(name.strip().lower())

    def reader_for(self, path: str) -> Optional[Reader]:
        """Prefer a whole filename to its extension. Unclaimed paths yield None."""
        base = path.rsplit("/", 1)[-1].lower()
        stem, dot, suffix = base.rpartition(".")
        return self._files.get(base) or (self._extensions.get(dot + suffix) if stem.strip(".") else None)

    def configured(self, entries: list) -> Tuple["Registry", Tuple[str, ...]]:
        """Apply valid declarations to a new registry, returning indexed diagnostics."""
        if not isinstance(entries, list):
            return self, ("readers must be a list",)
        result, issues = self, []
        for i, item in enumerate(entries):
            try:
                result = result.replacing(declared(item))
            except ValueError as error:
                issues.append("readers[%d] %s" % (i, error))
        return result, tuple(issues)

    def replacing(self, reader: Reader) -> "Registry":
        """Return a separate registry with one id replaced or appended."""
        by_name = dict(self._by_name)
        by_name[reader.NAME] = reader
        return Registry(by_name.values())


_default = Registry()
iter_readers = _default.iter_readers
get_reader = _default.get_reader
reader_for = _default.reader_for

DATA_EXTENSIONS = tuple(e for r in READERS if r.ROLE == "data" for e in r.EXTENSIONS)
REFERENCE_EXTENSIONS = (".xml", ".json", ".yml", ".yaml", ".properties", ".toml", ".txt", ".md", ".html", ".gradle")

"""Terraform declarations."""
from typing import Iterable, Tuple
import re
from .scan import Block, Quote, Syntax
from .base import Reader
from .line import LineReader


class TerraformReader(LineReader):
    """Identify Terraform declarations in source order."""
    NAME, LABEL = 'terraform', 'Terraform'
    EXTENSIONS = ('.tf', '.tfvars')
    SYNTAX = Syntax(("//", "#"), (Block("/*", "*/"),), (Quote('"', multiline=True), Quote("'"), Quote('`', multiline=True)))
    SUPPORTS = Reader.SUPPORTS

    def declarations(self, line: str, original: str) -> Iterable[Tuple[str, str]]:
        """Read the last quoted label of a block after checking its visible keyword."""
        word = line.split(None, 1)[0]
        if word in ("variable", "output", "resource", "data", "provider", "module"):
            labels = re.findall(r'"([\w.-]+)"', original.partition("{")[0])
            if labels:
                yield word, labels[-1]


READER = TerraformReader()

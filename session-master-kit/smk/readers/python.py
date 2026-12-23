"""Python definitions, inheritance and name-based calls."""
import ast
import builtins
import re
from typing import Optional, Sequence

from .base import Definition, Hierarchy, Options, Pattern, Reader, Reference, Result, Source
from .scan import Quote, Syntax
from .syntax import doc_text

PY_COMMON_METHODS = set("append extend insert pop remove clear copy get items keys values update setdefault add discard join split rsplit "
                        "strip lstrip rstrip startswith endswith replace lower upper format encode decode find index count sort "
                        "reverse read write readlines readline close flush splitlines isdigit isalpha group groups".split())
PY_BUILTINS = set(dir(builtins))


def _py_name(node):
    """Rightmost simple name of a Name / Attribute / Subscript / Call expression ('' when none)."""
    while isinstance(node, (ast.Subscript, ast.Call)):
        node = node.value if isinstance(node, ast.Subscript) else node.func
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


class _Visitor(ast.NodeVisitor):
    """Collect definitions and calls with lexical ownership in one walk."""

    def __init__(self, source, limit):
        """Prepare the collected rows, references and bases for SOURCE; LIMIT caps the signature length."""
        self.local, self.classes = set(), set()  # names declared or imported anywhere in the module
        self.builtin = set()  # positions in refs of bare builtin calls
        self.lines = source.text.split("\n")
        self.limit = limit
        self.rows, self.refs, self.bases = [], [], []
        self.parent = None

    def references(self):
        """The candidates to keep, decided once every name of the module is known."""
        seen, kept = set(), []
        for position, ref in enumerate(self.refs):
            if ref.kind == "qual":
                if ref.name.isupper() and ref.name not in self.classes:
                    continue
            elif (position in self.builtin and ref.name not in self.local) or (ref.caller, ref.name) in seen:
                continue
            else:
                seen.add((ref.caller, ref.name))
            kept.append(ref)
        return kept

    def _declare(self, node, kind):
        """Record a definition row for NODE, visit its children with it as the owner and return the row index."""
        self.local.add(node.name)
        owner = self.rows[self.parent].name if self.parent is not None else ""
        first = node.body[0]
        parts = []
        for lineno in range(node.lineno, first.lineno + 1):
            line = self.lines[lineno - 1]
            if lineno == first.lineno:
                line = line.encode()[:first.col_offset].decode()  # AST offsets count UTF-8 bytes
            parts.append(line.strip())
            if line.rstrip().endswith(":"):
                break
        signature = re.sub(r"\s+", " ", " ".join(parts)).strip().rstrip(":")[:self.limit]
        doc = ast.get_docstring(node)
        row = Definition(node.lineno, kind, node.name, signature, owner, doc_text(doc) if doc else "",
                         len(node.body) == 1 and doc is not None)
        key = len(self.rows)
        self.rows.append(row)
        previous = self.parent
        self.parent = key
        self.generic_visit(node)
        self.parent = previous
        return key

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        """Record simple base names in declaration order."""
        self.classes.add(node.name)
        bases = [name for name in map(_py_name, node.bases) if name and name != "object"]
        self.bases.append(Hierarchy(len(self.rows), bases[0] if bases else "", tuple(bases[1:])))
        self._declare(node, "class")

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        """Distinguish functions, methods and constructors."""
        member = self.parent is not None and self.rows[self.parent].kind == "class"
        self._declare(node, ("ctor" if node.name == "__init__" else "method") if member else "function")

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        """Remember the imported names."""
        self.local.update(alias.asname or alias.name for alias in node.names)

    def visit_Assign(self, node: ast.Assign) -> None:
        """Index simple module and class fields, including tuple unpacking."""
        if self.parent is None or self.rows[self.parent].kind == "class":
            owner = self.rows[self.parent].name if self.parent is not None else ""
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                for value in target.elts if isinstance(target, (ast.Tuple, ast.List)) else [target]:
                    if isinstance(value, ast.Name):
                        signature = self.lines[node.lineno - 1].strip()[:self.limit]
                        self.rows.append(Definition(node.lineno, "field", value.id, signature, owner))
        self.generic_visit(node)

    visit_AnnAssign = visit_Assign

    def visit_Call(self, node: ast.Call) -> None:
        """Keep the first call per definition and callee name, on the line of the callee name.

        Calls of builtins are dropped unless the file declares or imports that name. Calls of common collection and file methods
        are kept as `callx`: the query commands show them only when the project defines a function of that name."""
        func = node.func
        if isinstance(func, ast.Attribute):
            name, line = func.attr, func.end_lineno
            kind = "callx" if name in PY_COMMON_METHODS else "call"
        elif isinstance(func, ast.Name):
            name, line, kind = func.id, func.lineno, "call"
            if name in PY_BUILTINS:
                self.builtin.add(len(self.refs))
        else:
            name = ""
        if name:
            self.refs.append(Reference(line, kind, name, self.parent))
        self.generic_visit(node)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        """Record a class-like qualifier independently of the call."""
        if isinstance(node.value, ast.Name):
            name = node.value.id
            if name[:1].isupper():
                self.refs.append(Reference(node.lineno, "qual", name, self.parent))
        self.generic_visit(node)


class PythonReader(Reader):
    """Prefer syntax trees and recover declarations on unsupported syntax."""
    NAME, LABEL = "python", "Python"
    EXTENSIONS = (".py",)
    SUPPORTS = Reader.SUPPORTS + ("callers", "callees", "hier")
    INDEX_LINES = False
    MODIFIERS = ("async",)
    PATTERNS = (Pattern("class", "class"), Pattern("def", "function"))
    SYNTAX = Syntax(("#",), quotes=(Quote('"""', multiline=True), Quote("'" * 3, multiline=True),
                                    Quote('"'), Quote("'")))

    def extent(self, lines: Sequence[str], start: int, kind: str, cap: int) -> Optional[int]:
        """Find a header or function body within the requested excerpt."""
        text = "\n".join(lines[start - 1:start + cap])
        first = lines[start - 1]
        if kind in ("class", "fn", "function", "method", "ctor"):
            import textwrap
            fragment = textwrap.dedent(text)
            if kind == "class":
                from io import StringIO
                import tokenize
                depth = 0
                try:
                    for token in tokenize.generate_tokens(StringIO(fragment).readline):
                        if token.type != tokenize.OP:
                            continue
                        if token.string in ("(", "[", "{"):
                            depth += 1
                        elif token.string in (")", "]", "}"):
                            depth -= 1
                        elif token.string == ":" and depth == 0:
                            return start + token.start[0] - 1
                except (tokenize.TokenError, IndentationError):
                    pass
                return None
            try:
                return start + ast.parse(fragment).body[0].end_lineno - 1
            except (AttributeError, IndexError, SyntaxError, ValueError, RecursionError):
                indent = len(first) - len(first.lstrip())
                for i, line in enumerate(lines[start:start - 1 + cap + 1], start + 1):
                    if line.strip() and len(line) - len(line.lstrip()) <= indent:
                        return i - 1
                return None
        return super().extent(lines, start, kind, cap)

    def parse(self, source: Source, options: Options = Options()) -> Result:
        """Visit valid syntax or recover def and class lines from masked text."""
        try:
            tree = ast.parse(source.text, filename=source.path)
            visitor = _Visitor(source, options.signature_limit)
            visitor.visit(tree)
        except (SyntaxError, ValueError, RecursionError):
            return super().parse(source, options)._replace(recovered=True)
        return Result(tuple(visitor.rows), tuple(visitor.references()), tuple(visitor.bases))


READER = PythonReader()

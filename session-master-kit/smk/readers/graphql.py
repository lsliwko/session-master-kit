"""GraphQL declarations."""
from .scan import Quote, Syntax
from .base import Pattern
from .base import Reader
from .line import LineReader


class GraphqlReader(LineReader):
    """Identify GraphQL declarations in source order."""
    NAME, LABEL = 'graphql', 'GraphQL'
    EXTENSIONS = ('.graphql', '.gql')
    SYNTAX = Syntax(("#",), quotes=(Quote('"""', multiline=True), Quote('"')))
    MODIFIERS = ('extend',)
    PATTERNS = (
        Pattern('type', 'type'),
        Pattern('input', 'input'),
        Pattern('interface', 'interface'),
        Pattern('enum', 'enum'),
        Pattern('union', 'union'),
        Pattern('scalar', 'scalar'),
        Pattern('query', 'query'),
        Pattern('mutation', 'mutation'),
        Pattern('fragment', 'fragment'),
    )
    SUPPORTS = Reader.SUPPORTS


READER = GraphqlReader()

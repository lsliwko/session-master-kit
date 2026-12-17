"""Protobuf declarations."""
from .base import Pattern
from .base import Reader
from .line import LineReader


class ProtobufReader(LineReader):
    """Identify Protobuf declarations in source order."""
    NAME, LABEL = 'protobuf', 'Protobuf'
    EXTENSIONS = ('.proto',)
    PATTERNS = (
        Pattern('message', 'message'),
        Pattern('enum', 'enum'),
        Pattern('service', 'service'),
        Pattern('rpc', 'method'),
    )
    SUPPORTS = Reader.SUPPORTS


READER = ProtobufReader()

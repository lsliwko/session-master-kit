"""Line search without symbol extraction."""
from .base import Reader


class PlainReader(Reader):
    """Serve formats with no structured extraction."""
    NAME, LABEL = "plain", "Text"
    ROLE = "text"
    EXTENSIONS = (".ini", ".cfg", ".toml")
    SUPPORTS = ("show", "refs", "q")


READER = PlainReader()

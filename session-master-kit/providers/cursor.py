"""Compatibility import for smk.providers.cursor."""
from smk.providers.compat import forward as _forward

_forward(globals(), "cursor")

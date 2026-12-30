"""Compatibility import for smk.providers.claude."""
from smk.providers.compat import forward as _forward

_forward(globals(), "claude")

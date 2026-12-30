"""Compatibility import for smk.providers.gemini."""
from smk.providers.compat import forward as _forward

_forward(globals(), "gemini")

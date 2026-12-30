"""Compatibility import for smk.providers.ollama."""
from smk.providers.compat import forward as _forward

_forward(globals(), "ollama")

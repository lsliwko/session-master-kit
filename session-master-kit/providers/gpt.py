"""Compatibility import for smk.providers.gpt."""
from smk.providers.compat import forward as _forward

_forward(globals(), "gpt")

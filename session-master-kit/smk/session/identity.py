"""Compatibility import for process identity checks shared by providers and sessions."""
import sys

from smk.base import identity as _identity

__getattr__ = _identity.__getattribute__
if __name__ in sys.modules and vars(sys.modules[__name__]) is globals():
	sys.modules[__name__] = _identity

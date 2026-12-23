"""Results shared by the reads of one request."""
from contextlib import contextmanager
from contextvars import ContextVar
import copy

_KEPT = ContextVar("once_kept", default=None)


@contextmanager
def reads():
	"""Within this block `once` keeps results; an inner block uses those of the outer one. Nothing outlives the outermost block."""
	if _KEPT.get() is not None:
		yield
		return
	token = _KEPT.set({})
	try:
		yield
	finally:
		_KEPT.reset(token)


def reading():
	"""Whether a `reads` block is open."""
	return _KEPT.get() is not None


def once(name, state, compute):
	"""compute() of the first call for NAME within `reads`, again when STATE is no longer equal (a ledger state: another
	object); each caller gets its own copy. Without `reads` nothing is kept."""
	kept = _KEPT.get()
	if kept is None:
		return compute()
	hit = kept.get(name)
	if hit is None or hit[0] != state:
		hit = kept[name] = (state, compute())
	return copy.deepcopy(hit[1])

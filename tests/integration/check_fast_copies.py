"""Real probe of the Fast copies answer on the actual file system (no fake clone function)."""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(ROOT, "session-master-kit"))


def _real_probe():
	"""Probe a temporary project: on or off with a reason, probe files removed, second call served from the cache."""
	import dashboard as D
	C = D.M._submod("copies")
	with tempfile.TemporaryDirectory(prefix="smk-fast-") as d:
		old = {n: getattr(D.M, n) for n in ("PROJECT", "STATE", "CONFIG")}
		D.M.PROJECT, D.M.STATE, D.M.CONFIG = os.path.join(d, "p"), os.path.join(d, "s"), {}
		os.makedirs(D.M.PROJECT)
		os.makedirs(D.M.STATE)
		try:
			first = C.fast_copies()
			left = [n for n in os.listdir(D.M.STATE) if n.startswith(".smk-probe")]
			calls = []
			second = C.fast_copies(lambda *a: calls.append(a) or False)
		finally:
			for n, v in old.items():
				setattr(D.M, n, v)
	if first["state"] not in ("on", "off") or (first["state"] == "off" and not first["reason"]) or left or calls or second != first:
		return "FAIL", "first %s, left %s, second %s, new probes %d" % (first, left, second, len(calls))
	return "PASS", "%s %s" % (first["state"], first["reason"])


CHECKS = [("fast_copies_real_probe", _real_probe)]

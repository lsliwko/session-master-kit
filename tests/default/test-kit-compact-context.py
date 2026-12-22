#!/usr/bin/env python3
"""providers.last_context_tokens after a compact boundary returns the boundary's postTokens, not the dropped context. Run: python3 -I tests/default/test-kit-compact-context.py [KIT_ROOT]"""
import json, os, sys, tempfile
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)
root = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(root, "session-master-kit"))
import providers as P
use = lambda i, c: {"type": "assistant", "message": {"model": "claude-x", "usage": {"input_tokens": i, "cache_read_input_tokens": c, "cache_creation_input_tokens": 0}}}
bound = {"type": "system", "subtype": "compact_boundary", "compactMetadata": {"postTokens": 14000}}
def ctx(recs):
	"""Return the last main-context token count of a transcript holding RECS."""
	fd, p = tempfile.mkstemp(suffix=".jsonl"); os.write(fd, "\n".join(json.dumps(r) for r in recs).encode()); os.close(fd)
	try: return P.last_context_tokens(p, main_only=True)
	finally: os.unlink(p)
bad = 0
for name, got, want in (("plain", ctx([use(2, 100000)]), 100002), ("boundary last", ctx([use(2, 167000), bound]), 14000), ("request after boundary", ctx([use(2, 167000), bound, use(2, 20000)]), 20002)):
	ok = got == want; bad += not ok; print("PASS" if ok else "FAIL", name, got, want)
sys.exit(1 if bad else 0)

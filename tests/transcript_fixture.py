#!/usr/bin/env python3
"""Fake Claude Code transcripts for test-kit.sh: python3 transcript_fixture.py DIR AGENT_CONTEXT_TOKENS
Writes DIR/sess1.jsonl (main session, small context) and DIR/sess1/subagents/agent-abc123.jsonl (+ .meta.json) whose LAST request has
AGENT_CONTEXT_TOKENS of context. Layout and fields as in real transcripts (isSidechain / agentId / message.usage)."""
import json, os, sys

d, ctx = sys.argv[1], int(sys.argv[2])
os.makedirs(os.path.join(d, "sess1", "subagents"), exist_ok=True)


def rec(n, mid, usage, sidechain, extra=None):
	"""Build one assistant transcript record N with message id MID and USAGE."""
	r = {"type": "assistant", "isSidechain": sidechain, "timestamp": "2026-12-07T10:%02d:00.000Z" % n,
	     "message": {"id": mid, "model": "claude-test", "usage": usage, "content": [
	         {"type": "tool_use", "id": "t" + mid, "name": "Read", "input": {"file_path": "docs/big.md"}}]}}
	if sidechain:
		r["agentId"] = "abc123"
	return json.dumps(r)


def result(n, tid, text, sidechain):
	"""Build one tool_result transcript record N for tool use TID."""
	return json.dumps({"type": "user", "isSidechain": sidechain, "timestamp": "2026-12-07T10:%02d:30.000Z" % n,
	                   "message": {"content": [{"type": "tool_result", "tool_use_id": tid, "content": text}]}})


with open(os.path.join(d, "sess1.jsonl"), "w") as f:
	for i in range(3):
		f.write(rec(i, "m%d" % i, {"input_tokens": 10, "cache_read_input_tokens": 20000 + i * 1000, "cache_creation_input_tokens": 500, "output_tokens": 100}, False) + "\n")
		f.write(result(i, "tm%d" % i, "x" * 4000, False) + "\n")
with open(os.path.join(d, "sess1", "subagents", "agent-abc123.jsonl"), "w") as f:
	for i, c in enumerate([30000, 60000, ctx]):
		f.write(rec(i, "a%d" % i, {"input_tokens": 5, "cache_read_input_tokens": c - 505, "cache_creation_input_tokens": 400, "output_tokens": 200}, True) + "\n")
		f.write(result(i, "ta%d" % i, "y" * 8000, True) + "\n")
with open(os.path.join(d, "sess1", "subagents", "agent-abc123.meta.json"), "w") as f:
	json.dump({"description": "review job a", "model": "sonnet"}, f)

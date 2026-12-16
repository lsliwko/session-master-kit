"""A hanging probe must time out."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

Q = cases.fixture("test-kit-provider-quota-parsers").Q
assert Q._run_probe_command("sleep 5", timeout=0.2) is None

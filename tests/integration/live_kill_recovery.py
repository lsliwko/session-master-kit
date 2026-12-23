#!/usr/bin/env python3
"""The kill rounds of tests/kill_recovery.py for a few minutes: the SMK server, the task loop and the index watcher are killed at
random moments under writes. Usage: python3 -I live_kill_recovery.py [KIT_ROOT] [--seed N] [--seconds N]"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper)
import kill_recovery  # noqa: E402
sys.path.pop(0)

sys.exit(kill_recovery.main(seconds=180))

#!/usr/bin/env python3
"""Run one command with a time limit and kill its whole process tree on expiry (exit 124).
Usage: python tests/ci-step.py SECONDS COMMAND [ARGS...]"""
import subprocess, sys


def main():
    """Run the command; on timeout kill the tree (taskkill /T on Windows) and return 124."""
    limit, cmd = int(sys.argv[1]), sys.argv[2:]
    if sys.platform == "win32" and cmd[0].lower().endswith(".bat"):
        cmd = ["cmd.exe", "/d", "/c"] + cmd
    p = subprocess.Popen(cmd)
    try:
        return p.wait(timeout=limit)
    except subprocess.TimeoutExpired:
        print("CI-STEP TIMEOUT after %d s: %s" % (limit, " ".join(cmd)), flush=True)
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            p.kill()
        return 124


if __name__ == "__main__":
    sys.exit(main())

"""Shared test helper: copy the kit folder tree (scripts, providers/, templates/, ...) into a temp folder.

Tests that need a kit copy use copy_kit() instead of a list of file names, so a new kit module or a new providers/<name>.py needs
no test edit. Load it by path (python3 -I does not put the tests folder on sys.path on Python 3.11+):

    spec = importlib.util.spec_from_file_location("kitcopy", os.path.join(os.path.dirname(os.path.abspath(__file__)), "kitcopy.py"))
"""
import os
import shutil

KIT_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "session-master-kit")
# Project-owned or generated entries of a kit folder: never copied (a test creates its own plugins/, state and configuration).
_SKIP = ("__pycache__", ".state", "plugins", "briefs", "*.pyc", "session-master-config.json", "session-master.json",
         "session-master.example.json", ".DS_Store")


def copy_kit(dest, src=None):
	"""Copy the kit folder SRC (default: this checkout's session-master-kit/) into DEST, merging into an existing DEST; return DEST."""
	shutil.copytree(src or KIT_SRC, dest, ignore=shutil.ignore_patterns(*_SKIP), dirs_exist_ok=True)
	return dest

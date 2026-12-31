"""Shared helpers of the integration checks (tests/integration/check_*.py): paths, temp state, process spawning, kit modules.

run.py calls configure(project) once; checks import this module as `itlib`. All state lives in TMP (removed by run.py at the end)."""
import os
import shutil
import socket
import subprocess
import sys
import threading
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
KIT = os.path.join(ROOT, "session-master-kit")
sys.path.insert(0, KIT)
sys.dont_write_bytecode = True
TMP = STATE = None
PROCS = []
STOP = threading.Event()
PROJECT = ROOT
CONFIG = {}


def configure(project):
	"""Set PROJECT and CONFIG (the project's kit configuration) and the environment the kit modules read."""
	global PROJECT, CONFIG, TMP, STATE
	TMP = tkit.load_path("integration_sandbox", os.path.join(ROOT, "tests", "run-parallel.py")).run_folder()
	STATE = os.path.join(TMP, "state")
	os.makedirs(STATE, exist_ok=True)
	PROJECT = os.path.abspath(project)
	os.environ["SESSION_MASTER_PROJECT_DIR"] = PROJECT
	os.environ["SESSION_MASTER_DIR"] = STATE
	os.environ["SESSION_MASTER_STATE_ROOT"] = os.path.join(TMP, "root")
	os.environ["HOME"] = os.environ["USERPROFILE"] = os.path.join(TMP, "home")
	os.makedirs(os.environ["HOME"], exist_ok=True)
	P, _PQ = modules()
	CONFIG = P.load_config(PROJECT)


class Skip(Exception):
	"""Raised by a check whose dependency is absent; the message is the reason."""


def env_for(project, **extra):
	"""Environment for a kit subprocess working on PROJECT with the temp state folder."""
	e = dict(os.environ, SESSION_MASTER_PROJECT_DIR=project, CLAUDE_PROJECT_DIR=project, SESSION_MASTER_DIR=STATE,
	         CLAUDE_MASTER_DIR=STATE, MASTER_NO_CAFFEINE="1", MASTER_NO_STATS="1", PYTHONIOENCODING="utf-8")
	e.update(extra)
	return e


def run(argv, env=None, cwd=None, timeout=300, stdin=None):
	"""Run ARGV to completion; return (exit code, stdout + stderr text)."""
	r = subprocess.run(argv, env=env, cwd=cwd, capture_output=True, timeout=timeout, input=stdin)
	return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")


def spawn(argv, **kw):
	"""Start a background process and register it for the final cleanup."""
	p = subprocess.Popen(argv, **kw)
	PROCS.append(p)
	return p


def kill(p):
	"""Terminate process P (and wait); no error when it is already gone."""
	if p.poll() is None:
		p.terminate()
		try:
			p.wait(25)
		except subprocess.TimeoutExpired:
			p.kill()
			p.wait(25)


free_port = tkit.free_port


def temp_project(name="proj"):
	"""Copy the kit into TMP/NAME/session-master-kit (no tests, no caches) and return the project folder."""
	proj = os.path.join(TMP, name)
	if not os.path.isdir(proj):
		os.makedirs(proj)
		tkit.copy_kit(os.path.join(proj, "session-master-kit"), KIT, skip=("__pycache__", ".state", ".DS_Store"))
	return proj


def master_mod():
	"""Load master.py as a module (its helpers are included into that namespace); needs the environment set by main()."""
	import importlib.util
	return tkit.load_path("kit_master_it", tkit.kit_path("master", folder=KIT))


def modules():
	"""Import and return (providers, provider_quota) from this kit."""
	import providers as P
	import provider_quota as PQ
	return P, PQ


def wrap(fn):
	"""Adapt a check body that returns a detail string (or raises Skip / AssertionError) to the (status, detail) contract."""
	def run_it():
		"""Run the wrapped body and map its outcome to (status, detail)."""
		try:
			return "PASS", str(fn() or "")
		except Skip as ex:
			return "SKIP", str(ex)
		except AssertionError as ex:
			return "FAIL", str(ex)
	run_it.__name__ = fn.__name__
	return run_it

"""Manual scenarios requiring real ports, process scheduling or more time than the CI suite allows."""
import importlib.util
import os
from pathlib import Path

import itlib

_spec = importlib.util.spec_from_file_location("parallel", os.path.join(itlib.ROOT, "tests", "run-parallel.py"))
parallel = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(parallel)


class Sandbox(parallel.Runner):
	"""Reuse the suite sandbox without inheriting the integration project's state."""

	def sandbox_env(self, work):
		"""Give the scenario the same clean environment as a stand-alone test file."""
		env = super().sandbox_env(work)
		for key in ("SESSION_MASTER_PROJECT_DIR", "SESSION_MASTER_DIR", "MASTER_LEDGER_FILE", "CLAUDE_SESSION_PID"):
			env.pop(key, None)
		return env


def scenario(path):
	"""Run one complete scenario, including setup and teardown, in its own kit copy."""
	def body():
		"""Report the failed assertions as well as the end of the output."""
		if os.name == "nt" and path.stem in (
			"live_index_watch", "live_task_loop_e2e", "live_parallel", "live_helper_clis",
			"live_installer_setup", "live_1010", "live_gaps", "live_small_scripts", "live_probe",
		):
			raise itlib.Skip("requires POSIX processes or shell scripts")
		runner = Sandbox(itlib.ROOT, 1, check.process_timeout, None, itlib.TMP)
		try:
			rc, _, output = runner.run_one(os.path.join("integration", path.name), ["-I"], ["$P"])
			if getattr(itlib, "VERBOSE", False) and output:
				print("\n".join("  " + line for line in output.splitlines()), flush=True)
			if rc:
				failures = [line for line in output.splitlines() if line.startswith(("FAIL", "ERROR"))]
				raise AssertionError("exit %s: %s" % (rc, " | ".join(failures) or output[-1500:]))
			return path.name
		finally:
			runner.cleanup()
	check = itlib.wrap(body)
	check.process_timeout = parallel.DEFAULT_TIMEOUT
	return check


CHECKS = [(p.stem.replace("_", "-"), scenario(p)) for p in sorted(Path(__file__).parent.glob("live_*.py"))]

"""Check OpenCode model listing outcomes without starting a service."""
import os
import shutil
import sys
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "integration"))
import check_models as models  # noqa: E402


class OpenCodeModels(unittest.TestCase):
	"""Distinguish a managed service collision from other CLI failures."""

	def test_listing(self):
		"""Only a failed listing with an occupied managed port is skipped."""
		check = dict(models.CHECKS)["models_opencode"]
		busy = "Managed service port 49374 on 127.0.0.1 is already in use by PID 123"
		with patch.object(shutil, "which", return_value="opencode"), patch.object(models, "run") as run:
			run.return_value = (1, "Error: " + busy + " (/bin/service)")
			self.assertEqual(check(), ("SKIP", busy))
			run.return_value = (1, "Error: provider unavailable")
			self.assertEqual(check()[0], "FAIL")
			run.return_value = (0, "provider/model")
			self.assertEqual(check()[0], "PASS")


if __name__ == "__main__":
	unittest.main(argv=sys.argv[:1])

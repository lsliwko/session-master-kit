#!/usr/bin/env python3
"""Fast copies answer of the Context window panel: copies.fast_copies with a fake clone function."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402,F401  (shared test helper; a direct run gets folders of its own)

ROOT = Path(sys.argv.pop(1)).resolve() if len(sys.argv) > 1 and not sys.argv[1].startswith('-') else Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / 'session-master-kit'))
import dashboard as D

C = D.M._submod('copies')


class FastCopiesTests(unittest.TestCase):
	"""Probe results for one project and state folder in a private directory."""

	def setUp(self):
		"""Use private project and state folders and an empty cache."""
		directory = tempfile.TemporaryDirectory()
		self.addCleanup(directory.cleanup)
		self.root = Path(directory.name)
		self.project = self.root / 'project'
		self.state = self.root / 'state'
		self.project.mkdir()
		self.state.mkdir()
		self.set_master(PROJECT=str(self.project), STATE=str(self.state), CONFIG={})
		patch = mock.patch.dict(C._FAST_COPIES, clear=True)
		patch.start()
		self.addCleanup(patch.stop)
		self.calls = []

	def set_master(self, **values):
		"""Set globals of the master module and restore them when the test ends (the module is reached through a proxy)."""
		for name, value in values.items():
			old = getattr(D.M, name)
			self.addCleanup(setattr, D.M, name, old)
			setattr(D.M, name, value)

	def clone(self, ok=True):
		"""Return a fake clone function that records its calls and creates the output when OK."""
		def fake(src, dst):
			"""Record the call and create DST when the fake clone succeeds."""
			self.calls.append((src, dst))
			self.assertTrue(os.path.isfile(src))
			if ok:
				Path(dst).write_bytes(b'x')
			return ok
		return fake

	def left_over(self):
		"""Names of probe files left in the state and project folders."""
		return [p.name for folder in (self.state, self.state / 'copies', self.project) if folder.is_dir() for p in folder.iterdir()
		        if p.name.startswith('.smk-probe')]

	def test_on(self):
		"""A clone that works gives "on" and leaves nothing behind."""
		self.assertEqual(C.fast_copies(self.clone(True)), {'state': 'on', 'reason': ''})
		self.assertEqual(len(self.calls), 1)
		self.assertEqual(self.left_over(), [])
		self.assertEqual(list(self.project.iterdir()), [])

	def test_off_by_failure(self):
		"""A clone that fails gives "off" with a reason and removes the probe file."""
		answer = C.fast_copies(self.clone(False))
		self.assertEqual(answer['state'], 'off')
		self.assertIn('cannot clone', answer['reason'])
		self.assertEqual(self.left_over(), [])

	def test_off_by_volume(self):
		"""Different volumes give "off" without any probe or write."""
		real = os.stat

		def stat(path, *a, **k):
			"""Call the real stat; paths in the state folder report another device number."""
			result = real(path, *a, **k)
			if str(path).startswith(str(self.state)):
				return os.stat_result((result.st_mode, result.st_ino, result.st_dev + 1) + tuple(result)[3:])
			return result
		with mock.patch.object(C.os, 'stat', stat):
			answer = C.fast_copies(self.clone(True))
		self.assertEqual(answer['state'], 'off')
		self.assertIn('another volume', answer['reason'])
		self.assertEqual(self.calls, [])
		self.assertEqual(list(self.state.iterdir()), [])

	def test_windows(self):
		"""Windows makes full copies."""
		with mock.patch.object(C.PC, 'PLATFORM', 'win32'):
			answer = C.fast_copies(self.clone(True))
		self.assertEqual(answer['state'], 'off')
		self.assertIn('Windows', answer['reason'])
		self.assertEqual(self.calls, [])

	def test_unknown(self):
		"""A folder that cannot be written or read gives "unknown" and is not cached."""
		with mock.patch.object(C.tempfile, 'mkstemp', side_effect=PermissionError('no')):
			self.assertEqual(C.fast_copies(self.clone(True))['state'], 'unknown')
		with mock.patch.object(C, '_existing_dev', return_value=(None, None)):
			self.assertEqual(C.fast_copies(self.clone(True))['state'], 'unknown')
		self.assertEqual(self.calls, [])
		self.assertEqual(C.fast_copies(self.clone(True))['state'], 'on')	# not cached while unknown

	def test_cached(self):
		"""A second request makes no new probe until the lifetime ends or the folders change."""
		clone = self.clone(True)
		C.fast_copies(clone, now=1000)
		C.fast_copies(clone, now=1001)
		self.assertEqual(len(self.calls), 1)
		C.fast_copies(clone, now=1000 + C.FAST_COPIES_TTL + 1)
		self.assertEqual(len(self.calls), 2)
		other = self.root / 'copies-elsewhere'
		other.mkdir()
		self.set_master(CONFIG={'copies': {'dir': str(other) + '/{job}'}})
		C.fast_copies(clone, now=1000 + C.FAST_COPIES_TTL + 2)
		self.assertEqual(len(self.calls), 3)
		self.assertEqual(os.path.dirname(self.calls[-1][1]), str(other))

	def test_dashboard_field(self):
		"""The dashboard answer is the same object, probed in line outside the server."""
		with mock.patch.object(C, 'fast_copies', return_value={'state': 'on', 'reason': ''}):
			with mock.patch.dict(D._FAST_COPIES_STATE, {'answer': None, 'busy': False, 'async': False}):
				self.assertEqual(D._fast_copies(), {'state': 'on', 'reason': ''})


if __name__ == '__main__':
	unittest.main()

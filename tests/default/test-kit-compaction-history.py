#!/usr/bin/env python3
"""Compaction history: provider event lists, the history payload and the REST endpoint, with invented logs."""
import json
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


def write_rows(path, *rows):
	"""Append JSON records to PATH, one per line."""
	with path.open('a', encoding='utf-8') as stream:
		for row in rows:
			stream.write(json.dumps(row) + '\n')


def boundary(n=0, before=120000, after=17000, trigger='auto', **extra):
	"""Return a Claude compaction boundary; N spreads the timestamps."""
	meta = {'trigger': trigger, 'preTokens': before, 'postTokens': after, 'durationMs': 4200}
	meta.update(extra)
	return {'type': 'system', 'subtype': 'compact_boundary', 'timestamp': '2026-12-14T12:%02d:00Z' % (n % 60), 'compactMetadata': meta}


def token_count(n):
	"""Return a Codex token_count record whose request had N input tokens."""
	return {'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {'last_token_usage': {'input_tokens': n, 'cached_input_tokens': 0}}}}


class HistoryTests(unittest.TestCase):
	"""Exercise compaction_events() of each source and the payload built from it."""

	def setUp(self):
		"""Use a private folder for the fixtures."""
		directory = tempfile.TemporaryDirectory()
		self.addCleanup(directory.cleanup)
		self.folder = Path(directory.name)
		self.transcript = self.folder / 'master-id.jsonl'
		self.claude = D.P.get_provider('claude')
		self.gpt = D.P.get_provider('gpt')

	def events(self, provider, path, sid='master-id', log=None):
		"""Read the event list of a fixture session."""
		return provider.compaction_events(str(self.folder), sid, str(path) if path else None, str(log) if log else None)

	def test_claude_full_and_old_records(self):
		"""Known fields come through; an old record without metadata stays unknown, never 0."""
		write_rows(self.transcript, boundary(1), {'type': 'system', 'subtype': 'compact_boundary', 'timestamp': '2026-12-14T13:00:00Z'},
		           boundary(2, trigger='manual'))
		first, old, third = self.events(self.claude, self.transcript)
		self.assertEqual((first['pre_tokens'], first['post_tokens'], first['trigger'], first['duration_ms']), (120000, 17000, 'automatic', 4200))
		self.assertEqual((old['pre_tokens'], old['post_tokens'], old['trigger'], old['duration_ms']), (None, None, None, None))
		self.assertEqual(third['trigger'], 'manual')
		self.assertFalse(first['approximate'])

	def test_broken_lines_and_sidechain(self):
		"""Broken lines are skipped and sidechain boundaries of the main session are ignored."""
		with self.transcript.open('a', encoding='utf-8') as stream:
			stream.write('{not json\n')
		write_rows(self.transcript, dict(boundary(1), isSidechain=True), ['list'], boundary(2))
		events = self.events(self.claude, self.transcript)
		self.assertEqual([e['timestamp'] for e in events], ['2026-12-14T12:02:00Z'])

	def test_codex_with_and_without_token_counts(self):
		"""Sizes come from the nearest token counts and are marked approximate; without them only the time is known."""
		path = self.folder / 'rollout-master-id.jsonl'
		write_rows(path, {'type': 'compacted', 'payload': {}, 'timestamp': '2026-12-15T10:00:00Z'})
		with mock.patch.dict(os.environ, {'CODEX_TRANSCRIPTS_DIR': str(self.folder)}):
			plain = self.events(self.gpt, path)
			self.assertEqual((plain[0]['pre_tokens'], plain[0]['post_tokens'], plain[0]['approximate']), (None, None, False))
			path = self.folder / 'rollout-master-id-counted.jsonl'	# a new name: the offset cache keys on path and inode, and a freed inode may be reused at once
			write_rows(path, token_count(200000), {'type': 'compacted', 'payload': {}, 'timestamp': '2026-12-15T10:00:00Z'},
			           token_count(31000), token_count(35000))
			counted = self.events(self.gpt, path)
		self.assertEqual((counted[0]['pre_tokens'], counted[0]['post_tokens'], counted[0]['approximate']), (200000, 31000, True))

	def test_hook_log_fallback_and_no_source(self):
		"""The kit's hook log gives time, trigger and the size before; no log and no transcript means no history."""
		log = self.folder / 'compactions.jsonl'
		write_rows(log, {'event': 'pre', 'session_id': 'master-id', 'context': 90000, 'trigger': 'manual', 'ts': 10},
		           {'event': 'post', 'session_id': 'master-id', 'trigger': 'manual', 'ts': 12})
		events = self.events(self.claude, self.transcript, log=log)
		self.assertEqual((events[0]['pre_tokens'], events[0]['post_tokens'], events[0]['trigger']), (90000, None, 'manual'))
		self.assertIsNone(self.events(self.claude, self.transcript))
		self.assertIsNone(self.events(D.P.get_provider('gemini'), None, sid=None))

	def test_sixty_entries_payload(self):
		"""60 entries: newest first, limit, a summary over all of them, unknown sizes left out of the averages."""
		write_rows(self.transcript, *[boundary(i, before=100000 + i, after=20000) for i in range(60)],
		           {'type': 'system', 'subtype': 'compact_boundary', 'timestamp': '2026-12-14T14:00:00Z'})
		key = ('claude', 'master-id', str(self.transcript), None)
		with mock.patch.dict(D._COMPACTION_SOURCES, {'master': key}, clear=True), mock.patch.object(D.M, 'PROJECT', str(self.folder)), \
		     mock.patch.dict(os.environ, {'CLAUDE_TRANSCRIPTS_DIR': str(self.folder)}):
			data = D.compaction_history('master', 25)
			self.assertEqual(data['summary']['count'], 61)
			self.assertEqual(data['summary']['measured'], 60)
			self.assertEqual(len(data['entries']), 25)
			self.assertTrue(data['truncated'])
			self.assertIsNone(data['entries'][0]['pre_tokens'])	# the unknown (newest) record is first
			self.assertEqual(data['entries'][1]['reduction_tokens'], 100059 - 20000)
			self.assertEqual(data['entries'][1]['reduction_pct'], round(100.0 * 80059 / 100059, 1))
			self.assertEqual(data['summary']['total_reduction_tokens'], sum(100000 + i - 20000 for i in range(60)))
			with mock.patch.object(D, 'shared_snapshot') as snapshot:
				self.assertIsNone(D.compaction_history('agent:none'))
				snapshot.assert_called_once()

	def test_rest_endpoint(self):
		"""The endpoint validates its inputs, answers 404 without history and returns the payload."""
		api = D._load('dashboard_api_v2')
		api.bind(vars(D))
		with mock.patch.object(D, 'compaction_history', return_value={'entries': []}) as history:
			self.assertEqual(api.get_compactions(None, {'limit': ['5'], 'session': ['agent:x']}), {'entries': []})
			history.assert_called_with('agent:x', 5)
			self.assertEqual(api.get_compactions(None, {}), {'entries': []})
			history.assert_called_with('master', None)
		for query in ({'session': ['other']}, {'session': ['agent:']}, {'limit': ['0']}, {'limit': ['x']}, {'limit': ['5000']}):
			with self.assertRaises(api.ApiError) as raised:
				api.get_compactions(None, query)
			self.assertEqual(raised.exception.status, 400)
		with mock.patch.object(D, 'compaction_history', return_value=None), self.assertRaises(api.ApiError) as raised:
			api.get_compactions(None, {})
		self.assertEqual(raised.exception.status, 404)
		self.assertIn(('GET', r'/compactions'), [(v, p) for v, p, _ in api.ROUTES])


if __name__ == '__main__':
	unittest.main()

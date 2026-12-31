#!/usr/bin/env python3
"""Plugin interface with several threads: a database connection of its own for each, no closed output streams after overlapping actions,
an emit depth per thread; and a plugin folder whose name has brackets. Usage: python3 -I test-kit-plugin-faults.py [KIT_ROOT]"""
import gc
import os
import sqlite3
import sys
import threading
import unittest
from unittest.mock import patch
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import kit as tkit  # noqa: E402  (shared test helper)
sys.path.pop(0)

ROOT = os.path.abspath(sys.argv.pop(1)) if len(sys.argv) > 1 and not sys.argv[1].startswith("-") else tkit.ROOT
KIT = tkit.kit_dir(root=ROOT)
sys.path.insert(0, KIT)
import kit_loader  # noqa: E402
kit_loader.install()
from smk.base import flat  # noqa: E402
flat.KL, flat.KIT = kit_loader, KIT
from smk.pluginhost import loader  # noqa: E402


def in_thread(*calls):
	"""Run each of CALLS in a thread of its own, at the same time; return their results in this order (an exception is its type's name)."""
	out = [None] * len(calls)

	def one(at, call):
		"""Keep the result of CALL."""
		try:
			out[at] = call()
		except Exception as ex:
			out[at] = type(ex).__name__
	threads = [threading.Thread(target=one, args=pair, daemon=True) for pair in enumerate(calls)]
	for t in threads:
		t.start()
	for t in threads:
		t.join(50)
	return out


class Threads(unittest.TestCase):
	"""One plugin, called from several threads."""

	def setUp(self):
		"""A plugin without its files."""
		self.api = object.__new__(loader.PluginAPI)
		self.api.name = "demo"
		folder = tkit.temp_dir("kit-plugin-")
		self.api.state_path = lambda name: os.path.join(folder, name)
		self.api.log = lambda *what: None
		self.addCleanup(loader._sqlite_close_all)

	def test_each_thread_has_a_connection(self):
		"""A second thread reads what the first one wrote; in one thread the connection stays the same."""
		first = self.api.sqlite("store")
		first.execute("create table t(x)")
		first.execute("insert into t values (7)")

		def other():
			"""Two uses in another thread."""
			con = self.api.sqlite("store")
			return con.execute("select x from t").fetchone()[0], con is self.api.sqlite("store"), con is first
		self.assertEqual(in_thread(other, other), [(7, True, False)] * 2)
		self.assertIs(self.api.sqlite("store"), first)

	def test_the_end_of_a_thread_closes_its_connection(self):
		"""An unfinished write of a thread that ended holds up nobody, also before the next garbage collection."""
		main, left = self.api.sqlite("store"), []
		main.execute("create table t(x)")
		main.execute("pragma busy_timeout=0")

		def unfinished():
			"""Begin a write and leave."""
			left.append(self.api.sqlite("store"))
			left[0].execute("begin immediate")
		gc.disable()
		self.addCleanup(gc.enable)
		in_thread(unfinished)
		main.execute("insert into t values (1)")
		with self.assertRaises(sqlite3.ProgrammingError):
			left[0].execute("select 1")

	def test_overlapping_actions_restore_the_streams(self):
		"""The action that began first ends first: afterwards both streams are the ones from before, and nothing was printed."""
		before, inside, first_done = (sys.stdout, sys.stderr), threading.Event(), threading.Event()
		started = threading.Event()

		def first():
			"""Ends while the second one runs."""
			self.api._act("a", lambda: (started.set(), inside.wait(25), print("hidden")))
			first_done.set()

		def second():
			"""Begins while the first one runs."""
			started.wait(25)
			return self.api._act("b", lambda: (inside.set(), first_done.wait(25), print("hidden"), "result")[-1])
		try:
			self.assertEqual(in_thread(first, second)[1], "result")
			after = sys.stdout, sys.stderr
		finally:
			sys.stdout, sys.stderr = before
		self.assertEqual([a is b for a, b in zip(after, before)], [True, True])
		self.assertIsNone(self.api._act("c", lambda: 1 // 0))	# a failed one restores them too
		self.assertEqual([a is b for a, b in zip((sys.stdout, sys.stderr), before)], [True, True])

	def test_the_emit_depth_is_per_thread(self):
		"""Six emits at the same time all arrive; one that calls itself stops at the fifth level."""
		gate, levels = threading.Barrier(6), []
		rec = {"events": {"plugin.demo.test": [None]}}

		def together(_event, **_fields):
			"""Every emit is inside before one returns."""
			gate.wait(25)

		def nested(_event, **_fields):
			"""Emit again."""
			levels.append(self.api.emit("test"))
		with patch.object(loader, "loaded_plugins", lambda: [rec]):
			with patch.object(loader, "plugin_event", together):
				self.assertEqual(in_thread(*[lambda: self.api.emit("test")] * 6), [1] * 6)
			with patch.object(loader, "plugin_event", nested):
				self.assertEqual(self.api.emit("test"), 1)
		self.assertEqual(levels, [0, 1, 1, 1, 1])


class Folder(unittest.TestCase):
	"""Where the plugins are looked for."""

	def test_a_folder_with_brackets(self):
		"""The name of the folder is taken as it is."""
		folder = os.path.join(tkit.temp_dir("kit-plugin-"), "dir[1]")
		tkit.write(os.path.join(folder, "sample.py"), "def register(api):\n\tpass\n")
		seen = []
		with patch.object(loader, "plugin_dirs", lambda: [folder]), patch.object(loader, "_plugin_conf", dict), patch.object(loader, "_PLUGINS", None), \
				patch.object(loader, "_load_plugin", lambda rec: seen.append(rec["name"])), patch.dict(os.environ):
			os.environ.pop("MASTER_NO_PLUGINS", None)
			loader.load_plugins(force=True)
		self.assertEqual(seen, ["sample"])


if __name__ == "__main__":
	unittest.main()

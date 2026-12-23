#!/usr/bin/env python3
"""The hand-over of a hook call's socket to the hook process, with played hook processes: real socket pairs, threads and time limits.
Timing based, so it lives in the integration pack. Run via integration/run.py --only live-hook-handover"""
import os
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases  # noqa: E402

base = cases.fixture("test-kit-served-projects")
tkit = base.tkit


class HandOver(base.Served):
	"""The server keeps its copy of the child's socket only as long as the child needs it, within the time of the call."""

	def handed(self, *processes):
		"""(result of one hook call, hook processes asked, for each child: had the server still its copy of the socket) with played hook
		processes. "child": answers, after it has waited for the server to close its copy; "dies": takes the socket and ends without a
		child; "loses": takes the socket, drops it and goes on; "hangs": takes nothing; "silent": the child greets and never answers; "slow": greets after 0.6 s and answers 0.6 s later;
		"acks": says that the socket has arrived, then loses the child; "gone": the socket cannot be sent. A process that goes on counts as ended after 3 s, so that a call that waits too long ends."""
		import socket
		from smk.session import hook_calls
		pair, pairs, kept, threads, zygotes = socket.socketpair, [], [], [], []

		def recorded():
			"""socket.socketpair, remembered."""
			pairs.append(pair())
			return pairs[-1]

		def play(kind, hook, ended):
			"""The hook process of one call."""
			asked_for, fds, _, _ = socket.recv_fds(hook, 1, 1)
			if kind == "silent":
				conn = socket.socket(fileno=fds[0])
				hook_calls.send_msg(conn, {"pid": 0, "read": {}, "folders": {}})
				threading.Timer(3, conn.close).start()
				return
			if kind == "slow":
				time.sleep(0.6)
			with socket.socket(fileno=fds[0]) as conn:
				if kind == "acks" and asked_for == b"a":
					conn.send(b"+")
				if kind == "slow":
					hook_calls.send_msg(conn, {"pid": 0, "read": {}, "folders": {}})
					hook_calls.recv_msg(conn)
					time.sleep(0.6)
					hook_calls.send_msg(conn, {"rc": 2, "out": "", "err": "no"})
				if kind == "child":
					theirs, end = pairs[-1][1], time.monotonic() + 0.5	# the pair of this call
					while theirs.fileno() != -1 and time.monotonic() < end:
						time.sleep(0.01)
					kept.append(theirs.fileno() != -1)
					hook_calls.send_msg(conn, {"pid": 0, "read": {}, "folders": {}})
					hook_calls.recv_msg(conn)
					hook_calls.send_msg(conn, {"rc": 2, "out": "", "err": "no"})
			if kind == "dies":
				ended.set()

		for kind in processes:
			ctrl, hook = pair()
			self.addCleanup(ctrl.close)
			self.addCleanup(hook.close)
			ended, start = threading.Event(), time.monotonic()
			poll = lambda ended=ended, start=start: 0 if ended.is_set() or time.monotonic() - start > 3 else None
			if kind == "gone":
				hook.close()
			elif kind != "hangs":
				threads.append(threading.Thread(target=play, args=(kind, hook, ended), daemon=True))
				threads[-1].start()
			zygotes.append({"ctrl": ctrl, "names": set(), "proc": SimpleNamespace(poll=poll)})
		req = {"name": "hook", "stdin": "", "env": {}, "cwd": None}
		with mock.patch.object(self.api, "_zygote", side_effect=zygotes) as asked, mock.patch.object(self.api, "_NAMES", set()), \
		     mock.patch.object(socket, "socketpair", recorded):
			try:
				result = self.api._forked(req)
			except OSError as ex:
				result = type(ex).__name__, str(ex)
		for thread in threads:
			thread.join(5)
		self.assertEqual({end.fileno() for pair_ in pairs for end in pair_[1:]}, {-1})	# the server keeps no copy
		return result, asked.call_count, kept

	@base.FORK
	def test_socket_is_kept_until_the_child_has_it(self):
		"""The server closes its copy of the child's socket only after the child has answered on it: closed while still on its way, macOS
		can shut down its receiving side."""
		self.assertEqual(self.handed("child"), ((2, b"", b"no"), 1, [True]))

	@base.FORK
	def test_hook_process_that_ends_without_a_child(self):
		"""The server drops its copy when the hook process has ended, so the missing child is noticed at once and a new one is asked."""
		start = time.monotonic()
		self.assertEqual(self.handed("dies", "child"), ((2, b"", b"no"), 2, [True]))
		self.assertLess(time.monotonic() - start, self.api.HAND_OVER)

	@base.FORK
	def test_child_lost_while_the_hook_process_goes_on(self):
		"""After HAND_OVER seconds the server drops its copy: the read ends and a new child is asked, well within the client's time."""
		start = time.monotonic()
		self.assertEqual(self.handed("loses", "child"), ((2, b"", b"no"), 2, [True]))
		self.assertLess(time.monotonic() - start, 2)

	@base.FORK
	def test_child_lost_after_the_socket_has_arrived(self):
		"""The hook process's sign lets the server drop its copy at once, so a lost child is replaced without a wait."""
		start = time.monotonic()
		self.assertEqual(self.handed("acks", "child"), ((2, b"", b"no"), 2, [True]))
		self.assertLess(time.monotonic() - start, self.api.HAND_OVER)

	@base.FORK
	def test_hook_process_says_when_a_socket_has_arrived(self):
		"""Only to a server that asks for it (one started before an update does not); a call the server gave up does not end the process."""
		import socket
		code = ("import os, sys\nsys.path.insert(0, sys.argv[1])\nfrom smk.hooks import served\n"
		        "def child(conn, kit):\n\ttry:\n\t\tconn.send(b'x')\n\tfinally:\n\t\tos._exit(0)\n"
		        "served._child = child\nserved.zygote(sys.argv[1], int(sys.argv[2]))\n")
		ctrl, hook = socket.socketpair()
		with tempfile.TemporaryDirectory() as state, ctrl, hook:
			proc = subprocess.Popen([sys.executable, "-I", "-c", code, tkit.KIT, str(hook.fileno())], pass_fds=(hook.fileno(),),
			                        env=tkit.clean_env(SESSION_MASTER_DIR=state))
			try:
				for asks, gave_up, expected in ((b"a", True, None), (b"a", False, b"+x"), (b"h", False, b"x")):
					mine, theirs = socket.socketpair()
					with mine, theirs:
						mine.settimeout(30)
						if gave_up:
							mine.close()
						socket.send_fds(ctrl, [asks], [theirs.fileno()])
						if expected:
							self.assertEqual(b"".join(mine.recv(1) for _ in expected), expected)
						else:
							time.sleep(0.5)	# taken before this end of the socket closes
			finally:
				ctrl.close()
				proc.wait(30)

	@base.FORK
	def test_hook_process_that_takes_nothing(self):
		"""The wait for the child ends."""
		with mock.patch.object(self.api, "CALL_TIMEOUT", 0.2):
			result, asked, _ = self.handed("hangs")
		self.assertEqual((result[0], asked), ("TimeoutError", 1))

	def timed(self, hand_over, call_timeout, *processes):
		"""(result, hook processes asked, seconds) of handed() with these two limits."""
		start = time.monotonic()
		with mock.patch.object(self.api, "HAND_OVER", hand_over), mock.patch.object(self.api, "CALL_TIMEOUT", call_timeout):
			result, asked, _ = self.handed(*processes)
		return result, asked, time.monotonic() - start

	@base.FORK
	def test_hand_over_counts_in_the_time_of_the_call(self):
		"""The wait for the socket to arrive is part of CALL_TIMEOUT, also when it is the longer one."""
		for hand_over, call_timeout in ((0.6, 1.0), (5, 1.0)):
			result, asked, seconds = self.timed(hand_over, call_timeout, "hangs")
			self.assertEqual((result[0], asked), ("TimeoutError", 1))
			self.assertLess(seconds, 1.4)

	@base.FORK
	def test_new_child_gets_what_is_left_of_the_time(self):
		"""A lost child does not give the call a new CALL_TIMEOUT."""
		result, asked, seconds = self.timed(0.6, 1.0, "loses", "hangs")
		self.assertEqual((result[0], asked), ("TimeoutError", 2))
		self.assertLess(seconds, 1.4)

	@base.FORK
	def test_answer_has_its_own_time(self):
		"""The limit until the first message does not shorten the wait for the answer."""
		result, asked, _ = self.timed(1.0, 1.0, "slow")
		self.assertEqual((result, asked), ((2, b"", b"no"), 1))

	@base.FORK
	def test_child_that_never_answers(self):
		"""A child that greets and then is silent holds the call for CALL_TIMEOUT only."""
		with mock.patch.object(self.api, "CALL_TIMEOUT", 0.2):
			result, asked, _ = self.handed("silent")
		self.assertEqual((result[0], asked), ("TimeoutError", 1))

	@base.FORK
	def test_socket_that_cannot_be_sent(self):
		"""A hook process that is gone at the send gets no copy kept either; a new one takes the call."""
		self.assertEqual(self.handed("gone", "child"), ((2, b"", b"no"), 2, [True]))


if __name__ == "__main__":
	cases.run(HandOver)

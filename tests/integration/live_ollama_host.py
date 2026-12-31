"""Live scenarios for test-kit-ollama-host.py. Run via integration/run.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-ollama-host")
P = base.P
_Tags = base._Tags
http = base.http
threading = base.threading


class OllamaHostTest(base.OllamaHostTest):
	"""Exercise local and remote host probes and cache expiry."""
	def test_local_probe_not_cached(self):
		"""A loopback server reports its models and is asked again on every probe (no cache)."""
		srv = http.server.HTTPServer(("127.0.0.1", 0), _Tags)
		threading.Thread(target=srv.serve_forever, daemon=True).start()
		try:
			os.environ["SESSION_MASTER_OLLAMA_HOST"] = "http://127.0.0.1:%d" % srv.server_address[1]
			_Tags.hits = 0
			self.assertEqual(P.probe_ollama_models(), ("available", ["tiny:1b"]))
			self.assertEqual(P.detect_ollama_models(), ["tiny:1b"])
			self.assertEqual(_Tags.hits, 2)
		finally:
			srv.shutdown()
			srv.server_close()

	def test_expired_remote_answer_does_not_wait(self):
		"""An expired answer is returned at once; one background thread asks the server again and updates the cache."""
		url = "http://gpu-box.example:11434/api/tags"
		os.environ["SESSION_MASTER_OLLAMA_HOST"] = "http://gpu-box.example:11434"
		release, calls = threading.Event(), []

		def slow_answer(url, timeout):
			"""Answer only after RELEASE is set."""
			calls.append(url)
			release.wait(50)
			return "available", ["new:1b"]

		real = P._probe_ollama_url
		P._probe_ollama_url = slow_answer
		try:
			P._OLLAMA_PROBE_CACHE[url] = (0, "unavailable", [])
			self.assertEqual(P.probe_ollama_models(), ("unavailable", []))
			self.assertEqual(P.probe_ollama_models(), ("unavailable", []))
			release.set()
			for _ in range(2500):
				if P._OLLAMA_PROBE_CACHE[url][0]:
					break
				threading.Event().wait(0.01)
			self.assertEqual(P.probe_ollama_models(), ("available", ["new:1b"]))
			self.assertEqual(len(calls), 1)
		finally:
			release.set()
			P._probe_ollama_url = real

	def test_unreachable_local(self):
		"""A closed local port is reported as unavailable."""
		os.environ["SESSION_MASTER_OLLAMA_HOST"] = "http://127.0.0.1:9"
		self.assertEqual(P.probe_ollama_models(), ("unavailable", []))


if __name__ == "__main__":
	cases.run(OllamaHostTest)

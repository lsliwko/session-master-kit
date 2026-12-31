"""Live scenarios for test-dashboard-metrics.py. Run via integration/run.py."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-dashboard-metrics")
KIT = base.KIT
json = base.json
subprocess = base.subprocess
tempfile = base.tempfile


class AgentTimeAndShutdown(base.AgentTimeAndShutdown):
    """Check dashboard shutdown and request origin handling."""
    def test_shutdown_endpoint(self):
        """POST /api/v2/server/shutdown stops the server only for a same-origin request with the right server id, and GET never does."""
        import socket, threading, time, urllib.request, urllib.error
        with socket.socket() as sk:
            sk.bind(("127.0.0.1", 0))
            port = sk.getsockname()[1]
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, CLAUDE_RAG_DIR=tmp, CLAUDE_MASTER_DIR=tmp, SESSION_MASTER_DIR=tmp, MASTER_NO_STATS="1",
                       AGY_BIN="none", SMK_QUOTA_CACHE_ONLY="1")
            proc = subprocess.Popen([sys.executable, "-I", str(KIT / "dashboard.py"), "--port", str(port)], env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=tmp)
            try:
                base = f"http://127.0.0.1:{port}"
                for _ in range(500):
                    try:
                        sid = json.load(urllib.request.urlopen(base + "/api/server-id", timeout=25))["server_id"]
                        break
                    except Exception:
                        time.sleep(0.2)
                else:
                    self.fail("dashboard did not start")
                def post(origin):
                    """POST a shutdown request with the given Origin header and return the status code."""
                    h = {"Content-Type": "application/json"}
                    if origin:
                        h["Origin"] = origin
                    req = urllib.request.Request(base + "/api/v2/server/shutdown", json.dumps({"server_id": sid}).encode(), h)
                    try:
                        return urllib.request.urlopen(req, timeout=50).status
                    except urllib.error.HTTPError as err:
                        return err.code
                self.assertEqual(post("http://evil.example"), 403)
                self.assertEqual(post(None), 403)
                try:	# a GET must not shut the server down; a slow reply (timeout) is not a failure of this check
                    urllib.request.urlopen(base + "/api/v2/server/shutdown", timeout=75)
                except Exception:
                    pass
                self.assertIsNone(proc.poll())
                self.assertEqual(post(base), 202)
                self.assertEqual(proc.wait(timeout=75), 0)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=50)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()

    def test_origin_host_and_dash_description(self):
        """Requests with a foreign Host header and POSTs from a foreign Origin are refused with 403."""
        import socket, time, http.client, urllib.request
        with socket.socket() as sk:
            sk.bind(("127.0.0.1", 0))
            port = sk.getsockname()[1]
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, CLAUDE_RAG_DIR=tmp, CLAUDE_MASTER_DIR=tmp, SESSION_MASTER_DIR=tmp, MASTER_NO_STATS="1",
                       AGY_BIN="none", SMK_QUOTA_CACHE_ONLY="1")
            proc = subprocess.Popen([sys.executable, "-I", str(KIT / "dashboard.py"), "--port", str(port)], env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=tmp)
            try:
                for _ in range(500):
                    try:
                        urllib.request.urlopen(f"http://127.0.0.1:{port}/api/server-id", timeout=25)
                        break
                    except Exception:
                        time.sleep(0.2)
                def req(method, path, headers, body=None):
                    """Send a raw HTTP request with the given headers and return (status, body)."""
                    c = http.client.HTTPConnection("127.0.0.1", port, timeout=50)
                    c.putrequest(method, path, skip_host=True)
                    for k, v in headers.items():
                        c.putheader(k, v)
                    c.putheader("Content-Length", str(len(body or b"")))
                    c.endheaders(body or None)
                    return c.getresponse().status
                good = {"Host": f"127.0.0.1:{port}"}
                self.assertEqual(req("GET", "/api/server-id", good), 200)
                self.assertEqual(req("GET", "/api/v2/meta", {"Host": "evil.example"}), 403)  # F2
                body = b'{"x": 1}'
                for origin in ("http://localhost.evil.com", "http://127.0.0.1:1", "http://127.0.0.1.evil.com"):  # F1
                    self.assertEqual(req("POST", "/api/v2/tasks/1/close", dict(good, Origin=origin, **{"Content-Type": "application/json"}), body), 403)
            finally:
                proc.terminate()
                proc.wait(timeout=50)


if __name__ == "__main__":
	cases.run(AgentTimeAndShutdown)

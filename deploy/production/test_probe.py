"""Exercise the probe against a local server without providers or storage."""

import contextlib
import importlib.util
import io
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch


class ProbeTests(unittest.TestCase):
    """Check authorization isolation, redirect refusal and bounded results."""

    @classmethod
    def setUpClass(cls):
        """Load the standalone script without initializing the application."""
        source = Path(__file__).resolve().parents[2] / "scripts/production_probe.py"
        spec = importlib.util.spec_from_file_location("production_probe", source)
        cls.probe = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.probe)

    def run_probe(self, handler, *arguments):
        """Run requests against an isolated local HTTP fixture."""
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        output = io.StringIO()
        try:
            with contextlib.redirect_stdout(output):
                status = self.probe.main([
                    f"http://127.0.0.1:{server.server_port}",
                    "--allow-loopback-http", "--requests", "3", "--concurrency", "2",
                    *arguments,
                ])
            return status, json.loads(output.getvalue())
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_health_and_unauthenticated_boundary(self):
        """Accept anonymous health and require the protected route to reject it."""
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                self.send_response(200 if self.path == "/health" else 401)
                self.end_headers()
                self.wfile.write(b'{"status":"ok"}')

            def log_message(self, *args):
                pass

        status, report = self.run_probe(Handler)
        self.assertEqual(status, 0)
        self.assertEqual(len(seen), 6)
        self.assertTrue(all(token is None for _, token in seen))
        self.assertEqual(report["authenticated_get"]["expected_status"], 401)
        self.assertEqual(report["health"]["failure_rate"], 0)

    def test_bearer_only_reaches_authenticated_endpoint(self):
        """Keep Bearer headers off health requests and out of JSON reports."""
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{}')

            def log_message(self, *args):
                pass

        secret = "session-token-that-must-not-appear-in-report"
        with patch.dict(os.environ, {"TRACEMIND_PROBE_TOKEN": secret}):
            status, report = self.run_probe(Handler, "--use-token-env")
        self.assertEqual(status, 0)
        self.assertNotIn(secret, json.dumps(report))
        self.assertTrue(all(value is None for path, value in seen if path == "/health"))
        self.assertTrue(all(value == f"Bearer {secret}" for path, value in seen if path != "/health"))

    def test_redirect_is_failure_without_following(self):
        """Prevent redirects from sending requests or credentials elsewhere."""
        paths = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/do-not-follow")
                self.end_headers()

            def log_message(self, *args):
                pass

        status, report = self.run_probe(Handler)
        self.assertEqual(status, 1)
        self.assertNotIn("/do-not-follow", paths)
        self.assertEqual(report["health"]["failure_rate"], 1)

    def test_insecure_remote_and_unbounded_requests_rejected(self):
        """Reject remote cleartext transport and excessive request budgets."""
        for arguments in (["http://192.168.88.128"], ["https://example.test", "--requests", "1001"]):
            with self.subTest(arguments=arguments), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    self.probe.main(arguments)


if __name__ == "__main__":
    unittest.main()

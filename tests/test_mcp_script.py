#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""scripts/test_mcp.py against a local server that runs the real rpc layer on top of a fake Exchange.

    python3 tests/test_mcp_script.py
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "lib"))
sys.path.insert(0, HERE)

from fake_exchange import FakeExchange  # noqa: E402
from ewsmcp import ews, rpc, status  # noqa: E402

spec = importlib.util.spec_from_file_location("test_mcp_script_under_test", os.path.join(ROOT, "scripts", "test_mcp.py"))
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)

KEY = "k" * 64


class Server(BaseHTTPRequestHandler):
    accept_any_key = False

    def _reply(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if not Server.accept_any_key and self.headers.get("x-api-key") != KEY:
            return self._reply(403, {"error": "forbidden"})
        self._reply(200, rpc.handle_message(json.loads(body.decode())))

    def do_GET(self):
        self._reply(405, {"error": "POST only"})

    def log_message(self, *a):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        self.fx = FakeExchange()
        self.addCleanup(self.fx.stop)
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.saved = (ews.CREDENTIALS_PATH, status.OBSERVED_PATH, rpc._all_tools, Server.accept_any_key)
        ews.CREDENTIALS_PATH = os.path.join(self.tmp, "ews_credentials")
        status.OBSERVED_PATH = os.path.join(self.tmp, "observed_state.json")
        with open(ews.CREDENTIALS_PATH, "w") as f:
            json.dump(self.fx.config(), f)
        Server.accept_any_key = False
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.url = "http://127.0.0.1:{0}/mcp.py".format(self.httpd.server_address[1])
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        ews.CREDENTIALS_PATH, status.OBSERVED_PATH, rpc._all_tools, Server.accept_any_key = self.saved

    def run_script(self, **kw):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            failed = script.run(self.url, KEY, **kw)
        return failed, out.getvalue()


class ScriptTests(Base):
    def test_a_healthy_server_passes_every_check(self):
        failed, out = self.run_script(mail=True)
        self.assertEqual(failed, 0, out)
        for name in ("refuses a request without key", "refuses a wrong key", "GET is not supported", "initialize", "tools/list", "tools are annotated",
                     "no tool can send or change anything", "get_guide", "service_status", "mail_folders"):
            self.assertRegex(out, r"(?m)^ok\s+" + name, out)
        self.assertIn("exchange: OK", out)
        self.assertNotIn(KEY, out)
        self.assertNotIn("t3st-Passw0rd", out)

    def test_a_server_that_accepts_anybody_fails_and_nothing_authenticated_is_tried(self):
        Server.accept_any_key = True
        failed, out = self.run_script()
        self.assertGreaterEqual(failed, 1)
        self.assertRegex(out, r"(?m)^FAIL\s+refuses a request without key")
        self.assertIn("stopping before any authenticated call", out)
        self.assertEqual(self.fx.state.requests, [])

    def test_a_tool_that_could_send_is_reported(self):
        original = rpc._all_tools
        rpc._all_tools = lambda: original() + [{"name": "mail_send", "description": "x", "inputSchema": {"type": "object"}, "fn": lambda: {}, "annotations": {"readOnlyHint": False}}]
        failed, out = self.run_script()
        self.assertEqual(failed, 1, out)
        self.assertRegex(out, r"(?m)^FAIL\s+no tool can send or change anything.*mail_send")

    def test_a_missing_or_unannotated_tool_is_reported(self):
        original = rpc._all_tools
        rpc._all_tools = lambda: [t for t in original() if t["name"] != "mail_read"]
        failed, out = self.run_script()
        self.assertRegex(out, r"(?m)^FAIL\s+tools/list.*mail_read")
        rpc._all_tools = lambda: [dict(t, annotations=None) if t["name"] == "mail_read" else t for t in original()]
        failed, out = self.run_script()
        self.assertRegex(out, r"(?m)^FAIL\s+tools are annotated.*mail_read")

    def test_a_refused_login_fails_service_status(self):
        with open(ews.CREDENTIALS_PATH, "w") as f:
            json.dump(self.fx.config(password="wrong"), f)
        failed, out = self.run_script()
        self.assertEqual(failed, 1, out)
        self.assertRegex(out, r"(?m)^FAIL\s+service_status.*exchange: BAD_AUTH")

    def test_missing_credentials_fail(self):
        failed, out = self.run_script()
        self.assertEqual(failed, 0, out)
        os.unlink(ews.CREDENTIALS_PATH)
        failed, out = self.run_script()
        self.assertRegex(out, r"(?m)^FAIL\s+service_status.*exchange: MISSING_CREDENTIALS")

    def test_an_unreachable_server_is_a_clean_failure(self):
        self.url = "http://127.0.0.1:9/mcp.py"
        failed, out = self.run_script()
        self.assertGreaterEqual(failed, 1)
        self.assertNotIn("Traceback", out)


class CommandLineTests(unittest.TestCase):
    def test_usage_and_key_handling(self):
        self.addCleanup(setattr, sys, "stderr", sys.stderr)
        sys.stderr = io.StringIO()
        self.assertEqual(script.main(["test_mcp.py"]), 2)
        self.assertEqual(script.main(["test_mcp.py", "ftp://x"]), 2)
        self.assertEqual(script.main(["test_mcp.py", "http://x/", "--bogus"]), 2)
        saved = (script.ROOT, os.environ.pop("EWSMCP_KEY", None), os.environ.pop("EWSMCP_KEY", None))
        script.ROOT = tempfile.mkdtemp()
        try:
            self.assertIsNone(script.read_key())
            os.mkdir(os.path.join(script.ROOT, "config"))
            with open(os.path.join(script.ROOT, "config", "mcp_secret"), "w") as f:
                f.write("# comment\nx-api-key: abc123\n")
            self.assertEqual(script.read_key(), "abc123")
        finally:
            shutil.rmtree(script.ROOT, ignore_errors=True)
            script.ROOT = saved[0]


if __name__ == "__main__":
    unittest.main()

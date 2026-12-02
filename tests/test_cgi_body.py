#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""A CGI that answers without reading its request body makes Apache cut the response off mid-transfer
(seen live: curl "transfer closed with outstanding read data", Python IncompleteRead on every 403 with a body).
These tests pin that every early answer consumes the body first.

    python3 tests/test_cgi_body.py
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lib"))

from ewsmcp import cgi_runner  # noqa: E402

KEY = "a" * 64


class DrainTests(unittest.TestCase):
    def test_reads_exactly_the_announced_length(self):
        stream = io.BytesIO(b"x" * 1000)
        cgi_runner.drain_request_body(stream, {"CONTENT_LENGTH": "400"})
        self.assertEqual(stream.tell(), 400)

    def test_reads_nothing_without_a_body_announcement(self):
        for env in ({}, {"CONTENT_LENGTH": ""}, {"CONTENT_LENGTH": "0"}, {"CONTENT_LENGTH": "abc"}, {"CONTENT_LENGTH": "-5"}):
            stream = io.BytesIO(b"x" * 100)
            cgi_runner.drain_request_body(stream, env)
            self.assertEqual(stream.tell(), 0, env)

    def test_chunked_uploads_are_read_to_the_end_up_to_the_limit(self):
        stream = io.BytesIO(b"x" * 5000)
        cgi_runner.drain_request_body(stream, {"HTTP_TRANSFER_ENCODING": "chunked"})
        self.assertEqual(stream.tell(), 5000)
        stream = io.BytesIO(b"x" * 5000)
        cgi_runner.drain_request_body(stream, {"HTTP_TRANSFER_ENCODING": "chunked"}, limit=1000)
        self.assertEqual(stream.tell(), 1000)

    def test_the_limit_applies_to_announced_lengths_too(self):
        stream = io.BytesIO(b"x" * 5000)
        cgi_runner.drain_request_body(stream, {"CONTENT_LENGTH": "5000"}, limit=2048)
        self.assertEqual(stream.tell(), 2048)

    def test_a_short_or_broken_stream_never_raises(self):
        stream = io.BytesIO(b"x" * 10)
        cgi_runner.drain_request_body(stream, {"CONTENT_LENGTH": "400"})
        self.assertEqual(stream.tell(), 10)

        class Broken(object):
            def read(self, n):
                raise OSError("pipe closed")
        cgi_runner.drain_request_body(Broken(), {"CONTENT_LENGTH": "400"})


class RealCgiTests(unittest.TestCase):
    """mcp.py run as a CGI (a throwaway copy of the code, its own config and logs); the body is a file so the parent sees how much was read."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        shutil.copytree(os.path.join(ROOT, "lib"), os.path.join(cls.tmp, "lib"), ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copy(os.path.join(ROOT, "mcp.py"), cls.tmp)
        for d in ("config", "logs", "cache"):
            os.mkdir(os.path.join(cls.tmp, d))
        with open(os.path.join(cls.tmp, "config", "mcp_secret"), "w") as f:
            f.write("x-api-key: {0}\n".format(KEY))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_cgi(self, method="POST", key=None, body=b"", extra=None):
        path = os.path.join(self.tmp, "body")
        with open(path, "wb") as f:
            f.write(body)
        env = {"PATH": os.environ.get("PATH", ""), "GATEWAY_INTERFACE": "CGI/1.1", "REQUEST_METHOD": method,
               "CONTENT_LENGTH": str(len(body)), "CONTENT_TYPE": "application/json", "REMOTE_ADDR": "127.0.0.1"}
        if key is not None:
            env["HTTP_X_API_KEY"] = key
        env.update(extra or {})
        with open(path, "rb") as stdin:
            proc = subprocess.run([sys.executable, os.path.join(self.tmp, "mcp.py")], stdin=stdin, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=env, timeout=30, cwd=self.tmp)
            consumed = stdin.tell()
        return proc, consumed

    def test_a_rejected_request_has_its_whole_body_read_before_the_answer(self):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "pad": "p" * 200000}).encode()
        for key in (None, "wrong"):
            proc, consumed = self.run_cgi(key=key, body=body)
            self.assertTrue(proc.stdout.startswith(b"Status: 403 Forbidden\r\n"), proc.stdout[:80])
            self.assertEqual(consumed, len(body), "key={0!r}: the body must be consumed".format(key))
            self.assertEqual(proc.returncode, 0)

    def test_the_body_is_read_for_a_chunked_upload_too(self):
        body = b"y" * 70000
        proc, consumed = self.run_cgi(key="wrong", body=body, extra={"CONTENT_LENGTH": "", "HTTP_TRANSFER_ENCODING": "chunked"})
        self.assertTrue(proc.stdout.startswith(b"Status: 403"))
        self.assertEqual(consumed, len(body))

    def test_a_request_without_a_body_does_not_wait_for_one(self):
        proc, consumed = self.run_cgi(method="GET", key="wrong", body=b"")
        self.assertTrue(proc.stdout.startswith(b"Status: 403"))
        self.assertEqual(consumed, 0)

    def test_a_method_that_is_not_supported_also_reads_its_body(self):
        body = b"z" * 100000
        proc, consumed = self.run_cgi(method="PUT", key=KEY, body=body)
        self.assertTrue(proc.stdout.startswith(b"Status: 405"), proc.stdout[:120])
        self.assertEqual(consumed, len(body))

    def test_the_normal_path_still_answers_and_reads_the_body(self):
        body = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/list"}).encode()
        proc, consumed = self.run_cgi(key=KEY, body=body)
        self.assertTrue(proc.stdout.startswith(b"Status: 200"), proc.stdout[:200])
        self.assertEqual(consumed, len(body))
        self.assertIn(b"mail_search", proc.stdout)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""MCP endpoint, deployed as a CGI script.

Auth is enforced by the first import below (mcp_auth.check_or_abort()).
If the x-api-key header is missing or wrong, a 403 is written
and the process exits before anything else runs. Apache Basic Auth via
.htpasswd is optional extra defence -- see .htaccess.example.

One HTTP request in, one JSON-RPC response out, process exits. See
lib/ewsmcp/rpc.py for why that's an intentional simplification rather
than a half-finished persistent server.

Uncaught exceptions are turned into a 500 with the full traceback as the
body (see lib/ewsmcp/cgi_runner.py) -- there's no server log access to
rely on here, so the HTTP response has to be a debugging channel. The log
file at logs/ewsmcp.<host>.log is the other one.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))

# Auth check MUST come before any other application imports. On failure,
# mcp_auth writes a 403 response to stdout and calls sys.exit(0).
from ewsmcp import mcp_auth
mcp_auth.check_or_abort()

# Only reached if the secret matched.
import json

from ewsmcp import rpc
from ewsmcp.cgi_runner import drain_request_body, run_safely
from ewsmcp.logger import get_logger

log = get_logger("mcp")


def _read_body():
    raw_len = os.environ.get("CONTENT_LENGTH", "").strip()
    if raw_len.isdigit():
        n = int(raw_len)
        return sys.stdin.buffer.read(n) if n else b""
    # Chunked uploads: Apache may not set CONTENT_LENGTH; stdin ends with the body.
    return sys.stdin.buffer.read()


def _client_context():
    env = os.environ
    return "from={0} ua={1!r} accept={2!r} ctype={3!r} len={4!r} te={5!r}".format(
        env.get("REMOTE_ADDR", "?"), env.get("HTTP_USER_AGENT", "")[:60],
        env.get("HTTP_ACCEPT", "")[:60], env.get("CONTENT_TYPE", "")[:40],
        env.get("CONTENT_LENGTH", ""), env.get("HTTP_TRANSFER_ENCODING", ""))


def _reply(status, content_type, body, note):
    log.info("%s -> %s  %s", note, status, _client_context())
    return status, content_type, body


def main():
    method = os.environ.get("REQUEST_METHOD", "GET")

    if method != "POST":
        drain_request_body()
        return _reply("405 Method Not Allowed", "application/json", json.dumps(
            {"error": "this server only supports POST (no SSE stream support)"}), method)

    try:
        body = json.loads(_read_body().decode("utf-8"))
    except ValueError:
        return _reply("400 Bad Request", "application/json",
                      json.dumps({"error": "invalid JSON"}), "POST (unparseable body)")

    messages = body if isinstance(body, list) else [body]
    if not messages or not all(isinstance(m, dict) for m in messages):
        return _reply("400 Bad Request", "application/json",
                      json.dumps({"error": "expected a JSON-RPC object or array of objects"}),
                      "POST (bad shape)")

    note = "POST rpc=" + ",".join(str(m.get("method", "?")) for m in messages)
    responses = [r for r in (rpc.handle_message(m) for m in messages) if r is not None]

    if not responses:
        # Only notifications/responses were sent: spec says 202 with no body.
        return _reply("202 Accepted", "text/plain", "", note)
    payload = responses if isinstance(body, list) else responses[0]
    return _reply("200 OK", "application/json", json.dumps(payload), note)


if __name__ == "__main__":
    run_safely(main)

#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""CalDAV endpoint for the user's Exchange calendar (CGI). Behind Apache Basic Auth (scripts/make_caldav_auth.sh).

Point a CalDAV client (DAVx5, Thunderbird, ...) at  https://HOST/~USER/ews-mcp-cgi/caldav/dav.py/
Reads and writes the calendar over EWS (no DavMail). Nobody is ever notified of changes made here. See README.md.

Python-3.5-safe: no f-strings.
"""
import os
import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "lib"))

from ewsmcp import caldav, calindex, cgi_runner, ews, tzdata  # noqa: E402
from ewsmcp.logger import get_logger  # noqa: E402

log = get_logger("dav")
MAX_BODY = caldav.MAX_BODY


def respond(status, headers, body, head=False):
    reasons = {200: "OK", 201: "Created", 204: "No Content", 207: "Multi-Status", 301: "Moved Permanently", 400: "Bad Request", 403: "Forbidden", 404: "Not Found",
               405: "Method Not Allowed", 409: "Conflict", 412: "Precondition Failed", 413: "Payload Too Large", 500: "Internal Server Error", 502: "Bad Gateway", 503: "Service Unavailable"}
    out = sys.stdout.buffer
    out.write("Status: {0} {1}\r\n".format(status, reasons.get(status, "")).encode("ascii"))
    for k, v in headers:
        out.write("{0}: {1}\r\n".format(k, v.replace("\r", " ").replace("\n", " ")).encode("utf-8"))
    out.write(b"\r\n")
    if not head:
        out.write(body)
    out.flush()


def main(environ=None):
    env = os.environ if environ is None else environ
    method = env.get("REQUEST_METHOD", "GET").upper()
    if not env.get("REMOTE_USER"):
        cgi_runner.drain_request_body(environ=env)
        log.warning("REFUSED %s from %s: no REMOTE_USER (Apache Basic Auth not active here)", method, env.get("REMOTE_ADDR", "?"))
        respond(403, [("Content-Type", "text/plain")], b"Forbidden: this endpoint needs a login (Apache Basic Auth).\n")
        return 1
    try:
        length = int((env.get("CONTENT_LENGTH") or "0").strip() or 0)
    except ValueError:
        length = 0
    if length > MAX_BODY or length < 0:
        cgi_runner.drain_request_body(environ=env)
        respond(413, [("Content-Type", "text/plain")], b"request too large\n")
        return 1
    body = sys.stdin.buffer.read(length) if length else b""
    headers = dict((k[5:].replace("_", "-"), v) for k, v in env.items() if k.startswith("HTTP_"))
    request = caldav.Request(method, env.get("PATH_INFO", "/"), headers, body)
    try:
        cfg = ews.load_config()
        zone = tzdata.lookup(cfg["timezone"]) if cfg.get("timezone") else None
        if cfg.get("timezone") and zone is None:
            respond(500, [("Content-Type", "text/plain")], "config/ews_credentials: the time zone {0!r} is not known (use a Windows name such as 'W. Europe Standard Time' or an IANA name from the supported list)\n".format(cfg["timezone"]).encode())
            return 1
        client = ews.Ews(cfg, profile="caldav")
    except ews.EwsError as e:
        respond(500, [("Content-Type", "text/plain")], "{0}\n".format(e).encode())
        return 1
    root = os.path.join(_ROOT, "cache")
    index = calindex.Index(client, root, env["REMOTE_USER"])
    server = caldav.Server(client, index, env.get("SCRIPT_NAME", ""), zone or tzdata.DEFAULT, os.path.join(root, "caldav.write.lock"))
    try:
        response = caldav.handle(request, server)
    finally:
        client.close()
    log.info("%s %s -> %d", method, request.path, response.status)
    respond(response.status, response.headers, response.body, head=(method == "HEAD"))
    return 0


if __name__ == "__main__":
    if not os.environ.get("GATEWAY_INTERFACE"):
        sys.exit("caldav/dav.py is a CGI script: run it through the web server (see README.md). Offline tests: python3 tests/test_caldav_cgi.py")
    try:
        main()
    except Exception:  # noqa: BLE001 -- a complete answer, not a cut-off one
        import traceback
        log.error("dav.py crashed: %s", traceback.format_exc())
        respond(500, [("Content-Type", "text/plain")], b"internal error (see logs/)\n")

# SPDX-License-Identifier: GPL-2.0-or-later
"""Guarantee a well-formed, inspectable CGI response, always.

Plain `print("Status: ...")` CGI has a sharp edge: if anything raises
*after* you've started printing headers but before the blank line, you've
sent a malformed response -- Apache usually flattens that into a generic
500 with the real traceback only in its error log, which you may not be
able to read on shared webspace.

The fix is to never print anything until the full response (headers +
body) is known. run_safely() builds the response as plain strings first,
catches any exception from the handler, and only then does the actual
print() calls -- so an uncaught exception still produces one clean,
complete HTTP response with the traceback as the body, instead of a bare
500 and nothing else.
"""
import sys
if __name__ == "__main__":
    sys.exit("ewsmcp.cgi_runner is a library module, not a standalone script")

import os
import traceback

DRAIN_LIMIT = 1 << 20


def drain_request_body(stream=None, environ=None, limit=DRAIN_LIMIT):
    """Read and discard a request body that nobody is going to use.

    A CGI that answers (e.g. with a 403) and exits without reading its input makes Apache drop the connection
    in the middle of the response: the client gets a cut-off transfer instead of the answer. Call this before
    answering from any place that has NOT read the body. It reads only as many bytes as CONTENT_LENGTH
    announces (EOF-terminated for chunked uploads), at most `limit`, and never raises.
    """
    environ = os.environ if environ is None else environ
    try:
        n = int((environ.get("CONTENT_LENGTH") or "").strip() or 0)
    except ValueError:
        n = 0
    if not n and "chunked" in (environ.get("HTTP_TRANSFER_ENCODING") or "").lower():
        n = limit
    n = min(max(n, 0), limit)
    try:
        stream = sys.stdin.buffer if stream is None else stream
        while n > 0:
            chunk = stream.read(min(65536, n))
            if not chunk:
                break
            n -= len(chunk)
    except Exception:  # noqa: BLE001 -- best effort
        pass


def run_safely(handler):
    """handler() must return (status_line, content_type, body_str).

    On exception, synthesizes a 500 response whose body is the full
    traceback plus a dump of the CGI environment -- intentionally
    verbose, since the alternative is a server log you may not have.
    """
    try:
        status_line, content_type, body = handler()
    except Exception:
        status_line = "500 Internal Server Error"
        content_type = "text/plain"
        env_dump = "\n".join("{0}={1}".format(k, v) for k, v in sorted(os_environ().items()))
        body = (
            "UNCAUGHT EXCEPTION in CGI handler\n"
            "==================================\n\n"
            + traceback.format_exc() + "\n"
            "CGI environment\n"
            "================\n\n"
            + env_dump + "\n"
        )

    sys.stdout.write("Status: {0}\r\n".format(status_line))
    sys.stdout.write("Content-Type: {0}\r\n".format(content_type))
    sys.stdout.write("\r\n")
    sys.stdout.write(body)


def os_environ():
    import os

    # Never dump anything that could contain the Basic Auth password,
    # proxy credentials, or similar, even accidentally, into a response
    # body a client sees. Pattern-based rather than an exact list, since
    # we can't predict every sensitive-looking var across environments.
    sensitive_markers = ("AUTH", "PASS", "SECRET", "TOKEN", "PROXY", "COOKIE", "_KEY")
    return {
        k: ("<redacted>" if any(m in k.upper() for m in sensitive_markers) else v)
        for k, v in os.environ.items()
    }

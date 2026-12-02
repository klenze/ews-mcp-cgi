# SPDX-License-Identifier: GPL-2.0-or-later
"""MCP request authorization -- imported first, before any application code.

Validates the x-api-key header against config/mcp_secret (created by
scripts/setup.py). If the header is missing or wrong,
check_or_abort() writes a complete 403 response and calls sys.exit(0) --
the CGI process ends before any session material or tool code is touched.

Python-3.5-safe: no f-strings, no secrets module.
"""
import sys
if __name__ == "__main__":
    sys.exit("ewsmcp.mcp_auth is a library module, not a standalone script")

import hmac
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(_HERE))
_SECRET_PATH = os.path.join(_REPO_ROOT, "config", "mcp_secret")


class AuthError(Exception):
    pass


def _expected_secret():
    if not os.path.exists(_SECRET_PATH):
        raise AuthError(
            "config/mcp_secret not found -- run python3 scripts/setup.py first"
        )
    with open(_SECRET_PATH) as f:
        for line in f:
            line = line.strip()
            if line.startswith("x-api-key:"):
                val = line.split(":", 1)[1].strip()
                if val:
                    return val
    raise AuthError("config/mcp_secret is malformed (no x-api-key: line)")


def check():
    """Validate the incoming x-api-key header. Raises AuthError on failure."""
    expected = _expected_secret()
    provided = os.environ.get("HTTP_X_API_KEY", "")
    if not hmac.compare_digest(
        provided.encode("utf-8"), expected.encode("utf-8")
    ):
        raise AuthError("x-api-key header missing or incorrect")


def check_or_abort():
    """Verify auth; write a 403/500 and sys.exit(0) on any failure.

    Call this as the very first thing in a CGI entry point, before importing
    any application code. On success, returns normally and execution continues.
    """
    try:
        check()
        return
    except AuthError as e:
        _log_reject(str(e))
        _respond("403 Forbidden", "403 Forbidden", str(e))
    except Exception as e:  # noqa: BLE001
        _log_reject("auth check failed: {0}: {1}".format(type(e).__name__, e))
        _respond(
            "500 Internal Server Error",
            "500 Internal Server Error",
            "auth check failed: {0}: {1}".format(type(e).__name__, e),
        )


def _log_reject(reason):
    """Record a refused request (never the header value). Must not raise."""
    try:
        from .logger import get_logger
        env = os.environ
        key = env.get("HTTP_X_API_KEY", "")
        # Shape only, never the value: length plus whether it looks like a
        # pasted "x-api-key: token" line or has whitespace/non-hex characters.
        shape = "len={0} has_colon={1} has_space={2} hex_only={3}".format(
            len(key), ":" in key, " " in key,
            bool(key) and all(c in "0123456789abcdef" for c in key.lower()))
        get_logger("mcp_auth").warning(
            "REJECTED %s %s from %s ua=%r key_header_sent=%s key[%s]: %s",
            env.get("REQUEST_METHOD", "?"), env.get("REQUEST_URI", "?"),
            env.get("REMOTE_ADDR", "?"), env.get("HTTP_USER_AGENT", "")[:80],
            "HTTP_X_API_KEY" in env, shape, reason)
    except Exception:  # noqa: BLE001
        pass


def _respond(status, title, detail):
    # Nothing has read the request body yet: unread input makes Apache cut the response off mid-transfer.
    from .cgi_runner import drain_request_body
    drain_request_body()
    sys.stdout.write("Status: {0}\r\n".format(status))
    sys.stdout.write("Content-Type: text/plain\r\n\r\n")
    sys.stdout.write("{0}\n{1}\n".format(title, detail))
    sys.stdout.flush()
    sys.exit(0)

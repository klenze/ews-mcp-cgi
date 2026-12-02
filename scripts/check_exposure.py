#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check from OUTSIDE that nothing but the MCP endpoint (and the CalDAV endpoint, behind its login) is reachable over HTTP.

    python3 scripts/check_exposure.py https://HOST/~USER/ews-mcp-cgi/

Requests a list of paths that must never be served or executed (secrets, logs, code,
the .git directory, the CLI scripts, the tests, capture files) and reports any that answer with
anything other than 401/403/404/405. Needs no credentials and sends no secrets; it only makes GET
requests, and the paths are fixed, so it cannot execute anything that is properly denied. (If a
path IS executable, the GET runs that script: that is exactly what this check is for, so run it
right after deploying, not on a system you are unsure about.)

Exit status 0 = nothing exposed, 1 = at least one path answered, 2 = usage error.

Python-3.5-safe: no f-strings.
"""
import os
import sys

if os.environ.get("GATEWAY_INTERFACE"):      # not a CGI script: refuse before doing anything else
    sys.stdout.write("Status: 403 Forbidden\r\nContent-Type: text/plain\r\n\r\nThis is not a CGI script.\n")
    sys.exit(1)

import urllib.error
import urllib.request

MUST_BE_DENIED = [
    "config/mcp_secret", "config/ews_credentials", "config/observed_state.json", "config/proxy",
    "config/", "logs/", "cache/", "lib/", "lib/ewsmcp/tools.py", "lib/ewsmcp/ews.py", "lib/ewsmcp/ntlm.py",
    "scripts/", "scripts/ews_probe.py", "scripts/check_setup.py", "scripts/test_mcp.py",
    "tests/", "tests/test_ews.py", "tests/fake_exchange.py",
    ".git/config", ".git/HEAD", ".htaccess", ".htpasswd", ".gitignore", "README.md", "caldav/.htpasswd",
]
DENIED = (401, 403, 404, 405, 410)


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "ews-mcp-cgi-check-exposure"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code


def main(argv):
    if len(argv) != 2 or not argv[1].startswith("http"):
        sys.stderr.write(__doc__)
        return 2
    base = argv[1].rstrip("/") + "/"
    bad = 0
    for path in MUST_BE_DENIED:
        try:
            status = fetch(base + path)
        except Exception as e:  # noqa: BLE001
            print("?    {0}: {1}".format(path, e))
            bad += 1
            continue
        if status not in DENIED:
            bad += 1
            print("OPEN {0}: HTTP {1}".format(path, status))
    mcp = fetch(base + "mcp.py")
    print("mcp.py answers HTTP {0} ({1})".format(mcp, "expected: 403 without the x-api-key header" if mcp == 403 else "check this"))
    if bad:
        print("\n{0} of {1} paths are NOT denied: fix .htaccess (cp .htaccess.example .htaccess) before using this deployment.".format(bad, len(MUST_BE_DENIED)))
        return 1
    print("All {0} paths are denied.".format(len(MUST_BE_DENIED)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

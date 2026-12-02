#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Show which parts of this installation work: one state per service.

    python3 scripts/check_setup.py [--no-verify] [--json]

Same information as the MCP tool service_status: a live check of the Exchange login (one NTLM login and one request).

  --no-verify   do not log in to Exchange (reads the files and the last observation only)
  --json        machine-readable output

Exit status: 0 = nothing known to be broken, 1 = something is BAD_AUTH / UNREACHABLE / ERROR.
MISSING_CREDENTIALS is what you do next: python3 scripts/setup.py.

Python-3.5-safe: no f-strings.
"""
import os
import sys

if os.environ.get("GATEWAY_INTERFACE"):      # not a CGI script: refuse before doing anything else
    sys.stdout.write("Status: 403 Forbidden\r\nContent-Type: text/plain\r\n\r\nThis is not a CGI script.\n")
    sys.exit(1)

import json

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "lib"))

from ewsmcp import status  # noqa: E402

BROKEN = ("BAD_AUTH", "UNREACHABLE", "ERROR")


def main(argv):
    args = set(argv[1:])
    if args - {"--no-verify", "--json"}:
        sys.stderr.write(__doc__)
        return 2
    result = status.overview(verify="--no-verify" not in args)
    if "--json" in args:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(status.format_text(result))
        if result["services"]["exchange"]["state"] == "MISSING_CREDENTIALS":
            print("\nCreate config/ews_credentials: python3 scripts/setup.py")
    return 1 if any(e["state"] in BROKEN for e in result["services"].values()) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

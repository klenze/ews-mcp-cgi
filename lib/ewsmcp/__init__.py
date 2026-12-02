# SPDX-License-Identifier: GPL-2.0-or-later
"""ewsmcp: a minimal MCP server, deployed as CGI, for mail and calendar on an on-premises Exchange (EWS over NTLM).

Deliberately exposes only reading, searching and DRAFT-level writing: mail goes to the Drafts folder and the user
presses Send in the mail client; calendar entries are created without sending invitations. There is no tool to send
a message anywhere in this package -- that is intentional, enforced by omission (and by a request filter in ews.py),
not by a prompt instruction.
"""

import sys as _sys
if __name__ == "__main__":
    _sys.exit("ewsmcp is a package, not a standalone script")
del _sys

__version__ = "0.1.0"

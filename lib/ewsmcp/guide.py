# SPDX-License-Identifier: GPL-2.0-or-later
"""The usage guide, delivered two ways: as the MCP `instructions` of the initialize reply, and as the get_guide tool
(some clients do not show server instructions to the model; a tool is visible everywhere).

Python-3.5-safe: no f-strings.
"""
import sys
if __name__ == "__main__":
    sys.exit("ewsmcp.guide is a library module, not a standalone script")

import os


_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "instructions.md")


def text():
    parts = []
    try:
        with open(_FILE, encoding="utf-8") as f:
            parts.append(f.read().strip())
    except OSError:
        pass
    return "\n\n".join(p for p in parts if p)


def get_guide():
    return {"guide": text()}


TOOLS = [
    {
        "name": "get_guide",
        "description": "The usage guide for this server: what the mail and calendar tools can and cannot do, and the rules for handling mail content. Call it once at the start of a session.",
        "inputSchema": {"type": "object", "properties": {}},
        "fn": get_guide, "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
]

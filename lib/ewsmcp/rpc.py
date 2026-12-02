# SPDX-License-Identifier: GPL-2.0-or-later
"""Minimal MCP (JSON-RPC 2.0) wire handling, sized for one-shot CGI use.

CGI gives us exactly one request in, one response out, then the process
dies -- there is no persistent server object to hang MCP session state off
of. So this implements the stateless subset of the spec: every tool call
is independently authenticated (the x-api-key check in mcp_auth, before
anything else runs) and backed by the login in config/ews_credentials, rather
than an in-memory MCP session. We don't allocate or require an
Mcp-Session-Id; that's optional in the spec and skipping it keeps this
whole thing CGI-shaped instead of fighting CGI's lifecycle.

Only non-streaming responses are produced (no text/event-stream) -- there
is nothing here that needs server-initiated push.
"""
import sys
if __name__ == "__main__":
    sys.exit("ewsmcp.rpc is a library module, not a standalone script")

import json
import traceback

from . import ews
from . import guide as guide_module
from . import status as status_module
from . import tools as tools_module
from .logger import get_logger


def _coerce_args(schema, args):
    """Clients and models sometimes send a list or number as a JSON-encoded string ("[\\"a\\"]", "5", "true").
    Convert string values to the type the tool's schema declares; anything that does not convert is left as it is."""
    props = (schema or {}).get("properties") or {}
    out = dict(args)
    for name, value in args.items():
        kind = (props.get(name) or {}).get("type")
        if not isinstance(value, str) or kind is None:
            continue
        text = value.strip()
        try:
            if kind in ("array", "object") and text[:1] in ("[", "{"):
                parsed = json.loads(text)
                if isinstance(parsed, list if kind == "array" else dict):
                    out[name] = parsed
            elif kind == "integer" and text:
                out[name] = int(text)
            elif kind == "number" and text:
                number = float(text)
                out[name] = int(number) if number == int(number) else number
            elif kind == "boolean" and text.lower() in ("true", "false"):
                out[name] = text.lower() == "true"
        except (ValueError, OverflowError):
            pass
    return out


def _all_tools():
    return list(tools_module.TOOLS) + list(guide_module.TOOLS) + list(status_module.TOOLS)

log = get_logger("rpc")

PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "ews-mcp-cgi", "version": "0.1.0"}


def _error(id_, code, message):
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def _result(id_, result):
    return {"jsonrpc": "2.0", "id": id_, "result": result}


def _tool_content(payload) -> dict:
    text = json.dumps(payload, default=str, ensure_ascii=False, separators=(",", ":"))
    return {"content": [{"type": "text", "text": text}], "isError": False}


def _tool_error(message: str) -> dict:
    return {"content": [{"type": "text", "text": message}], "isError": True}


def handle_message(message):
    # (no return-type annotation: `dict | None` is 3.10+ syntax, and this
    # whole file targets whatever ancient python3 the webspace host has)
    method = message.get("method")
    id_ = message.get("id")
    params = message.get("params") or {}

    if method == "ping":
        return _result(id_, {})

    if method == "initialize":
        requested = params.get("protocolVersion")
        return _result(
            id_,
            {
                "protocolVersion": requested if requested in SUPPORTED_VERSIONS else PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
                "instructions": guide_module.text(),
            },
        )

    if method == "notifications/initialized":
        return None  # notification, no response

    if method == "tools/list":
        tool_defs = []
        for t in _all_tools():
            d = {"name": t["name"], "description": t["description"], "inputSchema": t["inputSchema"]}
            if t.get("annotations"):
                d["annotations"] = t["annotations"]
            tool_defs.append(d)
        return _result(id_, {"tools": tool_defs})

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        tool = next((t for t in _all_tools() if t["name"] == name), None)
        if tool is None:
            return _error(id_, -32602, "unknown tool: {0}".format(name))
        args = _coerce_args(tool.get("inputSchema"), args)
        missing = [r for r in ((tool.get("inputSchema") or {}).get("required") or []) if r not in args]
        if missing:
            return _result(id_, _tool_error("missing required argument(s): {0}".format(", ".join(missing))))
        try:
            result = tool["fn"](**args)
            return _result(id_, _tool_content(result))
        except ews.EwsError as e:
            # Expected failures (login refused, server unreachable, a request refused by the filter): say so plainly.
            log.warning("tool %s: %s: %s", name, type(e).__name__, e)
            return _result(id_, _tool_error("{0}".format(e)))
        except ValueError as e:
            # Tools raise ValueError for bad arguments: tell the caller plainly, keep the traceback in the log.
            log.warning("tool %s: %s: %s\n%s", name, type(e).__name__, e, traceback.format_exc(limit=5))
            return _result(id_, _tool_error("{0}".format(e)))
        except Exception as e:  # noqa: BLE001 -- surface to the caller, don't 500
            log.error("tool %s crashed: %s: %s\n%s", name, type(e).__name__, e, traceback.format_exc(limit=8))
            msg = "{0}: {1}\n{2}".format(type(e).__name__, e, traceback.format_exc(limit=3))
            return _result(id_, _tool_error(msg))

    if id_ is None:
        return None  # unknown notification, ignore
    return _error(id_, -32601, "method not found: {0}".format(method))

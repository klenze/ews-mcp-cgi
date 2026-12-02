#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check a deployed MCP endpoint from the outside, the way a client uses it.

    python3 scripts/test_mcp.py https://HOST/~USER/ews-mcp-cgi/mcp.py [--mail]

The key is taken from the environment variable EWSMCP_KEY, else from config/mcp_secret in this checkout;
it is only ever sent as the x-api-key header and never printed. Everything called is read-only (no cart tool).

Checks, one line each:
  * no key / wrong key / GET are refused (403 / 403 / 405)
  * initialize answers with the usage guide
  * tools/list lists the expected tools, each with annotations, and NO tool that could submit or approve an order
  * get_guide and service_status work (service_status logs in to Exchange: a refused login (BAD_AUTH), an unreachable server or a
    missing config/ews_credentials is reported as FAIL)
  * --mail: mail_folders, a read-only call that lists the mailbox's folders

Exit status 0 = all checks passed, 1 = at least one FAIL, 2 = usage error.

Python-3.5-safe: no f-strings.
"""
import os
import sys

if os.environ.get("GATEWAY_INTERFACE"):      # not a CGI script: refuse before doing anything else
    sys.stdout.write("Status: 403 Forbidden\r\nContent-Type: text/plain\r\n\r\nThis is not a CGI script.\n")
    sys.exit(1)

from http.client import IncompleteRead
import json
import re
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXPECTED_TOOLS = ("get_guide", "service_status", "mail_folders", "mail_search", "mail_read", "mail_draft", "mail_reply_draft", "calendar_list", "calendar_create")

FORBIDDEN_TOOL = re.compile(r"send|submit|delete|remove|move|forward|empty|expunge|update|purge", re.I)
BAD_SERVICE_STATES = ("BAD_AUTH", "UNREACHABLE", "ERROR")
TIMEOUT = 120


def read_key():
    key = os.environ.get("EWSMCP_KEY", "").strip()
    if key:
        return key
    try:
        with open(os.path.join(ROOT, "config", "mcp_secret")) as f:
            for line in f:
                if line.startswith("x-api-key:"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return None


def http(url, method="POST", key=None, payload=None):
    """(status, body text); HTTP errors are answers, not exceptions."""
    headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "ewsmcp-test"}
    if key is not None:
        headers["x-api-key"] = key
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                return resp.status, resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")
    except IncompleteRead as e:
        raise ConnectionError("the answer was cut off after {0} bytes (the server closed the connection mid-response; a CGI script "
                              "that does not read a request body does this)".format(len(e.partial)))


class Report(object):
    def __init__(self):
        self.failed = 0

    def ok(self, name, detail=""):
        print("ok    {0:<28} {1}".format(name, detail).rstrip())

    def info(self, name, detail=""):
        print("info  {0:<28} {1}".format(name, detail).rstrip())

    def fail(self, name, detail=""):
        self.failed += 1
        print("FAIL  {0:<28} {1}".format(name, detail).rstrip())

    def check(self, name, good, detail_ok="", detail_bad=""):
        (self.ok if good else self.fail)(name, detail_ok if good else detail_bad)
        return good


class Client(object):
    def __init__(self, url, key):
        self.url, self.key, self.n = url, key, 0

    def rpc(self, method, params=None):
        self.n += 1
        status, text = http(self.url, key=self.key, payload={"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}})
        if status != 200:
            raise RuntimeError("HTTP {0}: {1}".format(status, text[:200]))
        data = json.loads(text)
        if "error" in data:
            raise RuntimeError("JSON-RPC error: {0}".format(str(data["error"])[:200]))
        return data["result"]

    def tool(self, name, arguments=None):
        """(is_error, parsed JSON or text)"""
        res = self.rpc("tools/call", {"name": name, "arguments": arguments or {}})
        text = res["content"][0]["text"]
        if res.get("isError"):
            return True, text
        try:
            return False, json.loads(text)
        except ValueError:
            return False, text


def run(url, key, mail=False):
    rep = Report()

    def probe(name, expected, **kw):
        try:
            status, text = http(url, **kw)
        except OSError as e:     # URLError, timeouts, refused connections, cut-off answers
            rep.fail(name, "{0}".format(getattr(e, "reason", e)))
            return None
        rep.check(name, status == expected, "HTTP {0}".format(status), "HTTP {0} (expected {1})".format(status, expected))
        return text

    listing = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    probe("refuses a request without key", 403, key=None, payload=listing)
    text = probe("refuses a wrong key", 403, key="wrong-" + (key or "")[:6], payload=listing)
    if text is not None and '"tools"' in text:
        rep.fail("wrong key leaks nothing", "the answer to a wrong key contains the tool list")
    probe("GET is not supported", 405, method="GET", key=key)
    if rep.failed:
        print("\nAccess control is not as expected: stopping before any authenticated call.")
        return rep.failed

    c = Client(url, key)
    try:
        init = c.rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test_mcp", "version": "1"}})
    except Exception as e:  # noqa: BLE001
        rep.fail("initialize", str(e))
        return rep.failed
    guide = init.get("instructions") or ""
    rep.check("initialize", bool(init.get("serverInfo")) and len(guide) > 500, "server {0}, guide {1} chars".format(
        (init.get("serverInfo") or {}).get("name"), len(guide)), "no serverInfo or no usage guide in the answer")

    try:
        tools = c.rpc("tools/list")["tools"]
    except Exception as e:  # noqa: BLE001
        rep.fail("tools/list", str(e))
        return rep.failed
    names = [t["name"] for t in tools]
    missing = [n for n in EXPECTED_TOOLS if n not in names]
    rep.check("tools/list", not missing, "{0} tools".format(len(names)), "missing: {0}".format(", ".join(missing)))
    unannotated = [t["name"] for t in tools if not t.get("annotations")]
    rep.check("tools are annotated", not unannotated, "", "without annotations: {0}".format(", ".join(unannotated)))
    risky = [n for n in names if FORBIDDEN_TOOL.search(n)]
    rep.check("no tool can send or change anything", not risky, "none of the {0} names suggests it".format(len(names)),
              "SUSPICIOUS TOOL NAMES: {0}".format(", ".join(risky)))

    try:
        err, data = c.tool("get_guide")
        guide_len = 0 if err else len((data or {}).get("guide", ""))
        rep.check("get_guide", guide_len > 500, "{0} chars".format(guide_len), str(data)[:200])
    except Exception as e:  # noqa: BLE001
        rep.fail("get_guide", str(e))

    try:
        err, data = c.tool("service_status")
        if err:
            rep.fail("service_status", str(data)[:300])
        else:
            bad = [k for k, v in data["services"].items() if v["state"] in BAD_SERVICE_STATES or (k == "exchange" and v["state"] == "MISSING_CREDENTIALS")]
            rep.check("service_status", not bad, data["summary"], "{0} -- {1}".format(
                ", ".join("{0}: {1} ({2})".format(k, data["services"][k]["state"], data["services"][k].get("detail", "")) for k in bad), data["summary"]))
    except Exception as e:  # noqa: BLE001
        rep.fail("service_status", str(e))

    if mail:
        try:
            err, data = c.tool("mail_folders")
            rows = [] if err else (data.get("folders") or [])
            rep.check("mail_folders", not err and bool(rows), "{0} folders".format(len(rows)), str(data)[:300] if err else "answered with no folders")
        except Exception as e:  # noqa: BLE001
            rep.fail("mail_folders", str(e))

    print("\n{0}".format("All checks passed." if not rep.failed else "{0} check(s) FAILED.".format(rep.failed)))
    return rep.failed


def main(argv):
    args = [a for a in argv[1:] if not a.startswith("--")]
    flags = set(a for a in argv[1:] if a.startswith("--"))
    if len(args) != 1 or not args[0].startswith("http") or flags - {"--mail"}:
        sys.stderr.write(__doc__)
        return 2
    key = read_key()
    if not key:
        sys.stderr.write("No key: set EWSMCP_KEY or run on a checkout with config/mcp_secret.\n")
        return 2
    return 1 if run(args[0], key, mail="--mail" in flags) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

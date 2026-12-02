# SPDX-License-Identifier: GPL-2.0-or-later
"""What works right now, for the service_status tool and scripts/check_setup.py: one state per service.

  exchange   the mailbox (EWS login): checked live with one cheap request when asked

States: OK, UNVERIFIED (configured, never tried), MISSING_CREDENTIALS, BAD_AUTH (login refused), UNREACHABLE, ERROR.

Python-3.5-safe: no f-strings.
"""
import sys
if __name__ == "__main__":
    sys.exit("ewsmcp.status is a library module, not a standalone script")

import json
import os

from . import ews, filelock

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OBSERVED_PATH = os.path.join(_ROOT, "config", "observed_state.json")
_MISSING = object()


def entry(state, detail=None, provides=None):
    out = {"state": state}
    if detail:
        out["detail"] = detail
    if provides:
        out["provides"] = provides
    return out


class Observed(object):
    """A small dict-like store in config/observed_state.json: what one process saw is known to the next (see overview)."""

    def __init__(self, namespace):
        self.namespace = namespace
        self._memory = {}
        self._broken = False

    def _read(self):
        try:
            with open(OBSERVED_PATH) as f:
                data = json.load(f)
            section = data.get(self.namespace)
            return data, (section if isinstance(section, dict) else {})
        except (OSError, ValueError, AttributeError):
            return {}, {}

    def _change(self, fn):
        if self._broken:
            return fn(self._memory)
        try:
            with filelock.locked(OBSERVED_PATH + ".lock"):
                data, section = self._read()
                result = fn(section)
                data[self.namespace] = section
                tmp = "{0}.{1}.tmp".format(OBSERVED_PATH, os.getpid())
                with open(tmp, "w") as f:
                    json.dump(data, f)
                os.replace(tmp, OBSERVED_PATH)
                try:
                    os.chmod(OBSERVED_PATH, 0o600)
                except OSError:
                    pass
                return result
        except OSError:
            self._broken = True
            return fn(self._memory)

    def get(self, key, default=None):
        if self._broken:
            return self._memory.get(key, default)
        return self._read()[1].get(key, default)

    def __contains__(self, key):
        return self.get(key, _MISSING) is not _MISSING

    def __setitem__(self, key, value):
        self._change(lambda section: section.__setitem__(key, value))

    def pop(self, key, default=None):
        return self._change(lambda section: section.pop(key, default))


def observe(service, value):
    Observed("services")[service] = value


def observed(service):
    return Observed("services").get(service)


def _exchange(verify, client_factory=None):
    provides = "mail_* and calendar_* tools"
    try:
        ews.load_config()
    except ews.ConfigError as e:
        return entry("MISSING_CREDENTIALS", str(e), provides)
    if not verify:
        seen = observed("exchange")
        return dict(seen, provides=provides) if seen else entry("UNVERIFIED", "configured; not checked live", provides)
    client = (client_factory or ews.Ews)()
    try:
        folder = client.get_folder("inbox")
        result = entry("OK", "logged in; inbox has {0} messages ({1} unread)".format(folder["total"], folder["unread"]), provides)
    except ews.AuthError as e:
        result = entry("BAD_AUTH", str(e)[:200], provides)
    except ews.Unreachable as e:
        result = entry("UNREACHABLE", str(e)[:200], provides)
    except ews.EwsError as e:
        result = entry("ERROR", str(e)[:200], provides)
    except Exception as e:  # noqa: BLE001
        result = entry("ERROR", "{0}: {1}".format(type(e).__name__, str(e)[:160]), provides)
    finally:
        client.close()
    observe("exchange", dict((k, v) for k, v in result.items() if k != "provides"))
    return result


def overview(verify=True, client_factory=None):
    services = {"exchange": _exchange(verify, client_factory)}
    return {"summary": ", ".join("{0}: {1}".format(k, v["state"]) for k, v in services.items()), "services": services,
            "note": "exchange is checked live (one login and one request) unless verify=false."}


def format_text(result):
    width = max(len(k) for k in result["services"])
    return "\n".join("{0:<{w}}  {1:<20} {2}".format(name, e["state"], e.get("detail", ""), w=width).rstrip() for name, e in result["services"].items())


def service_status(verify=True):
    return overview(verify=verify)


TOOLS = [
    {
        "name": "service_status",
        "description": (
            "Whether the mailbox connection works: state of `exchange` (OK, BAD_AUTH = login refused, UNREACHABLE, MISSING_CREDENTIALS, ...) with a detail line. "
            "Call it when a mail or calendar tool fails. verify=false skips the live login check."
        ),
        "inputSchema": {"type": "object", "properties": {"verify": {"type": "boolean", "description": "check the login live (default true)"}}},
        "fn": service_status, "annotations": {"readOnlyHint": True, "openWorldHint": True},
    },
]

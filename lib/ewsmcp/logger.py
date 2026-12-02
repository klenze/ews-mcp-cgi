# SPDX-License-Identifier: GPL-2.0-or-later
"""Central logging for all ewsmcp components.

All components call get_logger(name) rather than logging.getLogger() directly.
This ensures everything lands in logs/ewsmcp.<hostname>.log (mode 0700
parent dir): each host that runs a CGI or script logs to its own file.

Log level is read from config/log_level at first call (one line: DEBUG / INFO /
WARNING / ERROR). Default: INFO. Changes to the file are picked up on the next
process start (CGI) or on the next get_logger() call in a fresh import chain.

Python-3.5-safe: no f-strings, no zoneinfo.
"""
import sys
if __name__ == "__main__":
    sys.exit("ewsmcp.logger is a library module, not a standalone script")

import logging
import os
import socket

_HERE = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.dirname(os.path.dirname(_HERE))
_LOGS_DIR = os.path.join(_REPO_ROOT, "logs")
_LEVEL_FILE = os.path.join(_REPO_ROOT, "config", "log_level")

_FMT = "%(asctime)s %(process)d %(name)s %(levelname)s %(message)s"
_configured = False


def _read_level():
    try:
        with open(_LEVEL_FILE) as f:
            name = f.read().strip().upper()
        return getattr(logging, name, logging.INFO)
    except OSError:
        return logging.INFO


def _configure():
    global _configured
    if _configured:
        return
    _configured = True

    level = _read_level()
    root = logging.getLogger("ewsmcp")
    root.setLevel(level)

    if not os.path.isdir(_LOGS_DIR):
        try:
            os.makedirs(_LOGS_DIR)
            os.chmod(_LOGS_DIR, 0o700)
        except OSError:
            pass

    # One file per host: O_APPEND is not atomic across NFS clients, so two
    # hosts appending to the same file corrupt it (zero-filled gaps).
    host = socket.gethostname().split(".")[0] or "unknown"
    log_path = os.path.join(_LOGS_DIR, "ewsmcp.{0}.log".format(host))
    try:
        fh = logging.FileHandler(log_path)
        fh.setLevel(level)
        fh.setFormatter(logging.Formatter(_FMT))
        root.addHandler(fh)
    except OSError:
        # Can't open log file -- fall back to stderr so we don't silently swallow errors.
        sh = logging.StreamHandler(sys.stderr)
        sh.setLevel(level)
        sh.setFormatter(logging.Formatter(_FMT))
        root.addHandler(sh)


def get_logger(name):
    """Return a configured logger named ewsmcp.<name>."""
    _configure()
    return logging.getLogger("ewsmcp." + name if name else "ewsmcp")

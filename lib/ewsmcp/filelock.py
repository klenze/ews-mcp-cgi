# SPDX-License-Identifier: GPL-2.0-or-later
"""A small cross-process lock on a file: exclusive create, with a timeout and stale-lock expiry.

Several CGI processes now work on the same state files (call counters, observed service states, tokens) at the
same time. Work under the lock is short (read, change, write), so the
default wait is a few seconds. A lock older than `stale` seconds belongs to a dead process and is taken over.

Python-3.5-safe: no f-strings.
"""
import sys
if __name__ == "__main__":
    sys.exit("ewsmcp.filelock is a library module, not a standalone script")

import errno
import os
import time


class LockTimeout(Exception):
    pass


class FileLock(object):
    def __init__(self, path, timeout=8.0, stale=30.0):
        self.path, self.timeout, self.stale = path, timeout, stale
        self._held = False

    def acquire(self):
        deadline = time.time() + self.timeout
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                os.close(fd)
                self._held = True
                return
            except OSError as e:
                if e.errno != errno.EEXIST:
                    raise        # e.g. the directory does not exist: not a reason to wait
            try:
                if time.time() - os.stat(self.path).st_mtime > self.stale:
                    os.unlink(self.path)
                    continue
            except OSError:
                continue         # it vanished: try again at once
            if time.time() > deadline:
                raise LockTimeout("lock {0} is held by another process".format(os.path.basename(self.path)))
            time.sleep(0.05)

    def release(self):
        if self._held:
            self._held = False
            try:
                os.unlink(self.path)
            except OSError:
                pass

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()
        return False


def locked(path, timeout=8.0, stale=30.0):
    """with locked(path): ...  -- falls back to no lock at all if the lock file cannot even be created
    (read-only directory): a counter that is slightly off is better than a tool that cannot run."""
    return _Optional(FileLock(path, timeout, stale))


class _Optional(object):
    def __init__(self, lock):
        self.lock = lock

    def __enter__(self):
        try:
            self.lock.acquire()
        except LockTimeout:
            pass          # a stuck holder must not stop every request: carry on unlocked
        except OSError:
            pass
        return self

    def __exit__(self, *exc):
        self.lock.release()
        return False

# SPDX-License-Identifier: GPL-2.0-or-later
"""The CalDAV endpoint's picture of the calendar: which resources exist (name, ETag) and their iCalendar text.

Exchange has no cheap "list everything with ETags", but SyncFolderItems gives the changes since a sync state. The index keeps the state and one
small entry per calendar item in a JSON file (cache/), shared by the CGI processes under a file lock. The iCalendar text of an item is
cached by (item id, change key), so a client re-reading an unchanged calendar costs one SyncFolderItems and no GetItem.

Resource names derive from the event UID ("<uid>.ics", unsafe characters replaced); two items with the same UID (Exchange allows that) keep the
first name and the others get a suffix from their item id, and are exported with that suffix in their UID so a client sees distinct events.

Python-3.5-safe: no f-strings.
"""
import sys
if __name__ == "__main__":
    sys.exit("ewsmcp.calindex is a library module, not a standalone script")

import hashlib
import json
import os
import re

from . import calconv, ews
from .filelock import FileLock

KINDS = ("Single", "RecurringMaster")
TEXT_CACHE_LIMIT = 2000


def _hash(text, n=8):
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:n]


def safe_name(uid):
    return re.sub(r"[^A-Za-z0-9._@=+-]", "_", uid)[:120]


def assign_names(items):
    """{item id: (resource name, exported uid)} for the entries (dicts with id, uid), stable for a given set of items."""
    names, used = {}, set()
    for entry in sorted(items, key=lambda e: e["id"]):
        uid = entry.get("uid") or "item-" + _hash(entry["id"])
        base = safe_name(uid)
        out_uid = uid
        if base + ".ics" in used:
            suffix = "-" + _hash(entry["id"], 6)
            base, out_uid = base + suffix, uid + suffix
        used.add(base + ".ics")
        names[entry["id"]] = (base + ".ics", out_uid)
    return names


def _atomic_write(path, data):
    tmp = "{0}.{1}.tmp".format(path, os.getpid())
    with open(tmp, "w") as f:
        f.write(data)
    os.replace(tmp, path)


class Index(object):
    def __init__(self, client, directory, user):
        self.client = client
        tag = re.sub(r"[^A-Za-z0-9_.-]", "_", user or "user")
        self.path = os.path.join(directory, "calindex.{0}.json".format(tag))
        self.text_path = os.path.join(directory, "caltext.{0}.json".format(tag))
        self.lock = FileLock(self.path + ".lock")
        self.state, self.items, self.names = None, {}, {}

    def _load(self):
        try:
            with open(self.path) as f:
                data = json.load(f)
            self.state, self.items = data.get("state"), data.get("items", {})
        except (IOError, OSError, ValueError):
            self.state, self.items = None, {}

    def _save(self):
        _atomic_write(self.path, json.dumps({"state": self.state, "items": self.items}))

    def refresh(self):
        """Bring the index up to date with Exchange."""
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self.lock.acquire()
        try:
            self._load()
            try:
                result = self.client.sync_calendar(self.state)
            except ews.EwsError as e:
                if e.code != "ErrorInvalidSyncStateData":
                    raise
                self.items = {}
                result = self.client.sync_calendar(None)
            if self.state is None:
                self.items = {}
            for gone in result["deleted"]:
                self.items.pop(gone, None)
            for it in result["items"]:
                if it["type"] in KINDS:
                    self.items[it["id"]] = it
                else:
                    self.items.pop(it["id"], None)
            self.state = result["state"]
            self._save()
        finally:
            self.lock.release()
        self.names = assign_names(list(self.items.values()))

    def ctag(self):
        return _hash(self.state or "", 16)

    def entries(self):
        """Index entries with 'name' and 'uid_out' added, sorted by name."""
        out = []
        for iid, entry in self.items.items():
            e = dict(entry)
            e["name"], e["uid_out"] = self.names[iid]
            out.append(e)
        return sorted(out, key=lambda e: e["name"])

    def find(self, name):
        for e in self.entries():
            if e["name"] == name:
                return e
        return None

    def find_uid(self, uid):
        return next((e for e in self.entries() if e["uid"] == uid), None)

    # -- iCalendar text ------------------------------------------------------------------------------------------------------------------

    def _load_texts(self):
        try:
            with open(self.text_path) as f:
                return json.load(f)
        except (IOError, OSError, ValueError):
            return {}

    def texts(self, entries):
        """{name: iCalendar text} for the entries, from the cache where the change key still matches."""
        cache = self._load_texts()
        result, missing = {}, []
        for e in entries:
            hit = cache.get(e["id"])
            if hit and hit[0] == e["changekey"] and hit[2] == e["uid_out"]:
                result[e["name"]] = hit[1]
            else:
                missing.append(e)
        if missing:
            details = self.client.get_calendar_items([e["id"] for e in missing])
            wanted = []
            for e, d in zip(missing, details):
                if not isinstance(d, ews.EwsError):
                    wanted.extend(m["id"] for m in d["modified"] if m.get("id"))
            exceptions = dict(zip(wanted, self.client.get_calendar_items(wanted))) if wanted else {}
            for e, d in zip(missing, details):
                if isinstance(d, ews.EwsError):
                    continue
                exc = [exceptions[m["id"]] for m in d["modified"] if m.get("id") in exceptions and not isinstance(exceptions[m["id"]], ews.EwsError)]
                text = calconv.calendar_text(d, exc, e["uid_out"])
                result[e["name"]] = text
                cache[e["id"]] = [e["changekey"], text, e["uid_out"]]
            live = set(self.items)
            cache = dict((k, v) for k, v in cache.items() if k in live)
            if len(cache) <= TEXT_CACHE_LIMIT:
                _atomic_write(self.text_path, json.dumps(cache))
        return result

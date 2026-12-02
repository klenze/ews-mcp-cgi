# SPDX-License-Identifier: GPL-2.0-or-later
"""An in-memory stand-in for the calendar half of ews.Ews (same method names and result shapes as the real client), for testing the CalDAV layer.
Its behaviour follows what a real Exchange 2010 server was seen to do (live-tested): a change key per change, a series' change key moves when an
exception or removed occurrence is added, UID is kept, all-day events are local midnight to midnight. Only daily and weekly series can be expanded."""
import copy
import datetime
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
from ewsmcp import ews, timeutil  # noqa: E402


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeCalendar(object):
    def __init__(self):
        self.items = {}         # id -> item dict (as parse_calendar_item); exceptions are items too (type Exception)
        self.version = 0
        self.log = []           # (version, kind, id)
        self.calls = []
        self.fail = None        # an EwsError raised by the next call

    def _bump(self, item_id):
        self.version += 1
        item = self.items[item_id]
        item["changekey"] = "CK{0}".format(self.version)
        item["last_modified"] = iso(datetime.datetime(2026, 1, 1) + datetime.timedelta(minutes=self.version))
        self.log.append((self.version, "up", item_id))

    def _maybe_fail(self):
        if self.fail is not None:
            e, self.fail = self.fail, None
            raise e

    # -- seeding ---------------------------------------------------------------------------------------------------------------------------

    def add(self, **fields):
        self.version += 1
        iid = "ID{0}".format(len(self.items) + 1)
        item = {"id": iid, "changekey": "CK{0}".format(self.version), "uid": "uid-" + iid, "subject": "", "body": "", "location": "", "start": "2030-01-01T09:00:00Z", "end": "2030-01-01T10:00:00Z",
                "original_start": "", "all_day": False, "tz_id": "W. Europe Standard Time", "tz_name": "", "tz_end_id": "W. Europe Standard Time", "sensitivity": "Normal", "reminder_set": False,
                "reminder_minutes": 0, "free_busy": "Busy", "is_meeting": False, "is_cancelled": False, "is_recurring": False, "type": "Single", "my_response": "", "organizer": {},
                "required": [], "optional": [], "sequence": 0, "recurrence": None, "modified": [], "deleted": [], "last_occurrence_end": "", "categories": [],
                "last_modified": "2026-01-01T00:00:00Z", "created": "2026-01-01T00:00:00Z", "stamp": "2026-01-01T00:00:00Z"}
        item.update(fields)
        self.items[iid] = item
        self.log.append((self.version, "up", iid))
        return item

    # -- the client interface ----------------------------------------------------------------------------------------------------------------

    def sync_calendar(self, state=None):
        self.calls.append("sync")
        self._maybe_fail()
        since = int(state) if state else 0
        seen, items, deleted = set(), [], []
        for version, kind, iid in reversed(self.log):
            if version <= since or iid in seen:
                continue
            seen.add(iid)
            if kind == "del" or iid not in self.items:
                deleted.append(iid)
            elif self.items[iid]["type"] in ("Single", "RecurringMaster"):
                it = self.items[iid]
                items.append({"id": iid, "changekey": it["changekey"], "uid": it["uid"], "start": it["start"], "end": it["end"], "all_day": it["all_day"], "type": it["type"],
                              "recurring": it["type"] == "RecurringMaster", "last_end": it["last_occurrence_end"]})
        return {"state": str(self.version), "items": items, "deleted": deleted}

    def get_calendar_items(self, ids):
        self.calls.append("get:{0}".format(len(ids)))
        self._maybe_fail()
        out = []
        for i in ids:
            if i not in self.items:
                out.append(ews.EwsError("not found", "ErrorItemNotFound"))
                continue
            item = copy.deepcopy(self.items[i])
            if item["type"] == "RecurringMaster":
                item["modified"] = [{"id": x["id"], "changekey": x["changekey"], "start": x["start"], "end": x["end"], "original_start": x["original_start"]}
                                    for x in self.items.values() if x.get("master") == i and x["type"] == "Exception"]
            out.append(item)
        return out

    def _from_event(self, item, ev):
        item.update({"subject": ev.summary, "body": ev.description, "location": ev.location, "start": iso(ev.start), "end": iso(ev.end), "all_day": ev.all_day,
                     "tz_id": ev.zone.windows_id if ev.zone else "UTC", "tz_end_id": ev.zone.windows_id if ev.zone else "UTC", "sensitivity": ev.sensitivity, "free_busy": ev.free_busy,
                     "reminder_set": ev.reminder_minutes is not None, "reminder_minutes": ev.reminder_minutes or 0, "categories": list(ev.categories)})

    def create_calendar_item(self, ev):
        self.calls.append("create")
        self._maybe_fail()
        item = self.add(uid=ev.uid)
        self._from_event(item, ev)
        item["required"] = [dict(a, response="Unknown") for a in ev.required]
        item["optional"] = [dict(a, response="Unknown") for a in ev.optional]
        if ev.recurrence:
            item["recurrence"], item["type"], item["is_recurring"] = ev.recurrence, "RecurringMaster", True
            item["last_occurrence_end"] = ""
        self._bump(item["id"])
        return {"id": item["id"], "changekey": item["changekey"]}

    def _occurrence_start(self, master, original_start_utc):
        rec = master["recurrence"]
        if not rec:
            return False
        first = timeutil.parse_utc(master["start"])
        orig = timeutil.parse_utc(original_start_utc)
        days = (orig - first).total_seconds() / 86400.0
        step = rec["interval"] * (7 if rec["pattern"] == "Weekly" else 1)
        ok = days >= 0 and days == int(days) and int(days) % step == 0 and rec["pattern"] in ("Daily", "Weekly")
        return ok and (rec["range"]["type"] != "Numbered" or int(days) // step < rec["range"]["count"])

    def find_occurrence(self, master_id, original_start_utc):
        self.calls.append("find")
        self._maybe_fail()
        master = self.items[master_id]
        for x in self.items.values():
            if x.get("master") == master_id and x["original_start"] == original_start_utc and x["type"] == "Exception":
                return {"id": x["id"], "changekey": x["changekey"], "uid": master["uid"]}
        if original_start_utc in master["deleted"] or not self._occurrence_start(master, original_start_utc):
            return None
        return {"id": "{0}#{1}".format(master_id, original_start_utc), "changekey": "virtual", "uid": master["uid"]}

    def update_calendar_item(self, item_id, changekey, ev, with_recurrence=True, with_attendees=True):
        self.calls.append("update")
        self._maybe_fail()
        if "#" in item_id:                    # first change of an occurrence: it becomes an exception
            master_id, original = item_id.split("#")
            master = self.items[master_id]
            exc = self.add(uid=master["uid"], type="Exception", master=master_id, original_start=original)
            self._from_event(exc, ev)
            self._bump(exc["id"])
            self._bump(master_id)
            return {"id": exc["id"], "changekey": exc["changekey"]}
        item = self.items[item_id]
        if item["changekey"] != changekey:
            raise ews.EwsError("stale", "ErrorIrresolvableConflict")
        self._from_event(item, ev)
        if with_attendees:
            item["required"] = [dict(a, response="Unknown") for a in ev.required]
            item["optional"] = [dict(a, response="Unknown") for a in ev.optional]
        if with_recurrence:
            item["recurrence"] = ev.recurrence
            item["type"] = "RecurringMaster" if ev.recurrence else "Single"
            item["is_recurring"] = bool(ev.recurrence)
        self._bump(item_id)
        if item.get("master"):
            self._bump(item["master"])
        return {"id": item_id, "changekey": item["changekey"]}

    def delete_calendar_item(self, item_id):
        self.calls.append("delete")
        self._maybe_fail()
        if "#" in item_id:
            master_id, original = item_id.split("#")
            self.items[master_id]["deleted"].append(original)
            self._bump(master_id)
            return
        item = self.items.pop(item_id, None)
        if item is None:
            raise ews.EwsError("not found", "ErrorItemNotFound")
        self.version += 1
        self.log.append((self.version, "del", item_id))
        if item.get("master"):
            self.items[item["master"]]["deleted"].append(item["original_start"])
            self._bump(item["master"])

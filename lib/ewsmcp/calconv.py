# SPDX-License-Identifier: GPL-2.0-or-later
"""Converting between Exchange calendar items (ews.parse_calendar_item dicts) and iCalendar events.

  calendar_text(master, exceptions, uid)   an Exchange series or single event (and its exception items) -> iCalendar text for a CalDAV client
  parse_event(text, default_zone)          an iCalendar text from a client -> Event model (master, excluded dates, overrides), Unsupported if it cannot be represented
  rule_from_ews / recurrence_from_rule     recurrence patterns, both ways

Times: a zone Exchange names and this module knows is written as TZID with a VTIMEZONE block; anything else is written in UTC (exact for single
events, an hour off after a daylight-saving change for a recurring one). All-day events are DATE values (Exchange stores local midnight to
local midnight; DTEND is the exclusive next day).

Python-3.5-safe: no f-strings.
"""
import sys
if __name__ == "__main__":
    sys.exit("ewsmcp.calconv is a library module, not a standalone script")

import datetime
import re

from . import ical, timeutil, tzdata

PRODID = "-//ews-mcp-cgi//CalDAV endpoint//EN"
DAYS = {"Monday": "MO", "Tuesday": "TU", "Wednesday": "WE", "Thursday": "TH", "Friday": "FR", "Saturday": "SA", "Sunday": "SU"}
DAY_NAMES = dict((v, k) for k, v in DAYS.items())
INDEXES = {"First": 1, "Second": 2, "Third": 3, "Fourth": 4, "Last": -1}
INDEX_NAMES = {1: "First", 2: "Second", 3: "Third", 4: "Fourth", -1: "Last"}
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
PARTSTAT = {"Accept": "ACCEPTED", "Decline": "DECLINED", "Tentative": "TENTATIVE", "Organizer": "ACCEPTED"}
WEEKDAYS = [(0, "MO"), (0, "TU"), (0, "WE"), (0, "TH"), (0, "FR")]
WEEKEND = [(0, "SA"), (0, "SU")]


class Unsupported(ValueError):
    """The event uses something this bridge cannot represent in Exchange (the message says what)."""


# -- time helpers --------------------------------------------------------------------------------------------------------------------------------

def zone_of(item):
    return tzdata.resolve(item.get("tz_id"), item.get("tz_name"))


def _value(utc_dt, zone):
    return ical.Value("zoned", zone.to_local(utc_dt), zone.iana) if zone and zone.iana != "UTC" else ical.Value("utc", utc_dt)


def _all_day_date(utc_dt, zone):
    """The local calendar date an all-day event starts on: local midnight in its zone (rounded to the nearest date if the zone is unknown)."""
    local = (zone or tzdata.DEFAULT).to_local(utc_dt)
    return (local + datetime.timedelta(hours=12)).date()


def _put(comp, name, value):
    text, params = ical.format_value(value)
    comp.add(name, text, **params)


# -- recurrence ---------------------------------------------------------------------------------------------------------------------------------

def rule_from_ews(rec, zone):
    """EWS recurrence dict (ews.parse_recurrence) -> iCalendar rule dict."""
    pat, n = rec["pattern"], rec.get("interval", 1)
    if pat == "Daily":
        rule = {"FREQ": "DAILY", "INTERVAL": n}
    elif pat == "Weekly":
        rule = {"FREQ": "WEEKLY", "INTERVAL": n, "BYDAY": [(0, DAYS[d]) for d in rec.get("days", []) if d in DAYS]}
        if rec.get("first_day") in DAYS:
            rule["WKST"] = DAYS[rec["first_day"]]
    elif pat == "AbsoluteMonthly":
        rule = {"FREQ": "MONTHLY", "INTERVAL": n, "BYMONTHDAY": [rec["day_of_month"]]}
    elif pat == "RelativeMonthly":
        rule = {"FREQ": "MONTHLY", "INTERVAL": n}
        rule.update(_relative(rec))
    elif pat == "AbsoluteYearly":
        rule = {"FREQ": "YEARLY", "BYMONTH": [MONTHS.index(rec["month"]) + 1], "BYMONTHDAY": [rec["day_of_month"]]}
    elif pat == "RelativeYearly":
        rule = {"FREQ": "YEARLY", "BYMONTH": [MONTHS.index(rec["month"]) + 1]}
        rule.update(_relative(rec))
    else:
        raise Unsupported("recurrence pattern {0} is not supported".format(pat))
    if rule.get("INTERVAL") == 1 or "INTERVAL" in rule and rule["INTERVAL"] is None:
        rule["INTERVAL"] = 1
    rng = rec.get("range", {})
    if rng.get("type") == "Numbered":
        rule["COUNT"] = rng["count"]
    elif rng.get("type") == "EndDate" and rng.get("end"):
        end = datetime.datetime.strptime(rng["end"], "%Y-%m-%d")
        local = end.replace(hour=23, minute=59, second=59)
        rule["UNTIL"] = ical.Value("utc", zone.to_utc(local) if zone else local)
    return rule


def _relative(rec):
    """BYDAY / BYSETPOS / BYMONTHDAY for a 'third Thursday', 'last weekday', 'first day' pattern."""
    index = INDEXES[rec["index"]]
    days = rec.get("days", [])
    if len(days) == 1 and days[0] in DAYS:
        return {"BYDAY": [(index, DAYS[days[0]])]}
    if days == ["Weekday"]:
        return {"BYDAY": list(WEEKDAYS), "BYSETPOS": [index]}
    if days == ["WeekendDay"]:
        return {"BYDAY": list(WEEKEND), "BYSETPOS": [index]}
    if days == ["Day"]:
        return {"BYMONTHDAY": [index]}
    raise Unsupported("recurrence on {0} is not supported".format(" ".join(days)))


def recurrence_from_rule(rule, start_date, zone):
    """iCalendar rule dict -> EWS recurrence dict, for an event whose first occurrence is on `start_date` (local). Unsupported if it has no EWS equivalent."""
    freq, n = rule["FREQ"], rule.get("INTERVAL", 1)
    byday, bymonthday, bymonth, bysetpos = rule.get("BYDAY"), rule.get("BYMONTHDAY"), rule.get("BYMONTH"), rule.get("BYSETPOS")
    if freq == "DAILY":
        if byday or bymonthday or bymonth or bysetpos:
            raise Unsupported("a daily rule with BYDAY/BYMONTHDAY/BYMONTH is not supported")
        rec = {"pattern": "Daily", "interval": n}
    elif freq == "WEEKLY":
        if bymonthday or bymonth or bysetpos or (byday and any(num for num, _d in byday)):
            raise Unsupported("this weekly rule is not supported")
        days = [DAY_NAMES[d] for _num, d in byday] if byday else [DAY_NAMES[_WEEKDAY_CODES[start_date.weekday()]]]
        rec = {"pattern": "Weekly", "interval": n, "days": days, "first_day": DAY_NAMES[rule.get("WKST", "MO")]}
    elif freq == "MONTHLY":
        rec = _monthly_or_yearly(rule, start_date, "Monthly")
        rec["interval"] = n
    else:
        if n != 1:
            raise Unsupported("a yearly rule with an interval other than 1 is not supported")
        if bymonth is not None and len(bymonth) != 1:
            raise Unsupported("a yearly rule over several months is not supported")
        rec = _monthly_or_yearly(rule, start_date, "Yearly")
        rec["month"] = MONTHS[(bymonth[0] if bymonth else start_date.month) - 1]
    if "COUNT" in rule:
        rng = {"type": "Numbered", "start": start_date.strftime("%Y-%m-%d"), "count": rule["COUNT"]}
    elif "UNTIL" in rule:
        u = rule["UNTIL"]
        end = u.dt if u.kind == "date" else ((zone.to_local(u.dt) if zone else u.dt) if u.kind == "utc" else u.dt).date()
        rng = {"type": "EndDate", "start": start_date.strftime("%Y-%m-%d"), "end": end.strftime("%Y-%m-%d")}
    else:
        rng = {"type": "NoEnd", "start": start_date.strftime("%Y-%m-%d")}
    rec["range"] = rng
    return rec


_WEEKDAY_CODES = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]


def _monthly_or_yearly(rule, start_date, kind):
    byday, bymonthday, bysetpos = rule.get("BYDAY"), rule.get("BYMONTHDAY"), rule.get("BYSETPOS")
    if bymonthday is not None:
        if len(bymonthday) != 1 or byday or bysetpos:
            raise Unsupported("this {0} rule is not supported".format(kind.lower()))
        day = bymonthday[0]
        if day < 0:
            if kind == "Monthly" and day == -1:
                return {"pattern": "RelativeMonthly", "days": ["Day"], "index": "Last"}
            raise Unsupported("a day counted from the end of the month is not supported")
        return {"pattern": "Absolute" + kind, "day_of_month": day}
    if byday:
        if bysetpos:
            if len(bysetpos) != 1 or bysetpos[0] not in INDEX_NAMES:
                raise Unsupported("this BYSETPOS is not supported")
            names = sorted(d for _n, d in byday)
            if names == sorted(d for _n, d in WEEKDAYS):
                days = ["Weekday"]
            elif names == sorted(d for _n, d in WEEKEND):
                days = ["WeekendDay"]
            elif names == sorted(_WEEKDAY_CODES):
                days = ["Day"]
            else:
                raise Unsupported("this combination of weekdays is not supported")
            return {"pattern": "Relative" + kind, "days": days, "index": INDEX_NAMES[bysetpos[0]]}
        if len(byday) == 1 and byday[0][0] in INDEX_NAMES:
            return {"pattern": "Relative" + kind, "days": [DAY_NAMES[byday[0][1]]], "index": INDEX_NAMES[byday[0][0]]}
        raise Unsupported("this weekday rule is not supported")
    return {"pattern": "Absolute" + kind, "day_of_month": start_date.day}


# -- Exchange -> iCalendar -------------------------------------------------------------------------------------------------------------------------

def _person(comp, name, who, **params):
    addr = (who or {}).get("address", "")
    if not addr or "@" not in addr:
        return
    if who.get("name"):
        params["CN"] = who["name"]
    comp.add(name, "mailto:" + addr, **params)


def _vevent(item, uid, zone, recurrence_id=None, master=None):
    ev = ical.Component("VEVENT")
    ev.add("UID", uid)
    stamp = item.get("stamp") or item.get("last_modified") or item.get("created")
    ev.add("DTSTAMP", (timeutil.parse_utc(stamp) if stamp else datetime.datetime.utcnow()).strftime("%Y%m%dT%H%M%SZ"))
    if item.get("created"):
        ev.add("CREATED", timeutil.parse_utc(item["created"]).strftime("%Y%m%dT%H%M%SZ"))
    if item.get("last_modified"):
        ev.add("LAST-MODIFIED", timeutil.parse_utc(item["last_modified"]).strftime("%Y%m%dT%H%M%SZ"))
    ev.add("SEQUENCE", str(item.get("sequence", 0)))
    if recurrence_id is not None:
        _put(ev, "RECURRENCE-ID", recurrence_id)
    start, end = timeutil.parse_utc(item["start"]), timeutil.parse_utc(item["end"])
    if item.get("all_day"):
        d1, d2 = _all_day_date(start, zone), _all_day_date(end, zone)
        if d2 <= d1:
            d2 = d1 + datetime.timedelta(days=1)
        _put(ev, "DTSTART", ical.Value("date", d1))
        _put(ev, "DTEND", ical.Value("date", d2))
    else:
        _put(ev, "DTSTART", _value(start, zone))
        _put(ev, "DTEND", _value(end, zone))
    ev.add("SUMMARY", ical.escape_text(item.get("subject", "")))
    if item.get("location"):
        ev.add("LOCATION", ical.escape_text(item["location"]))
    if (item.get("body") or "").strip():
        ev.add("DESCRIPTION", ical.escape_text(item["body"].replace("\r\n", "\n").rstrip()))
    sens = item.get("sensitivity", "Normal")
    if sens in ("Personal", "Private"):
        ev.add("CLASS", "PRIVATE")
    elif sens == "Confidential":
        ev.add("CLASS", "CONFIDENTIAL")
    fb = item.get("free_busy", "Busy")
    ev.add("TRANSP", "TRANSPARENT" if fb == "Free" else "OPAQUE")
    if item.get("is_cancelled"):
        ev.add("STATUS", "CANCELLED")
    elif fb == "Tentative":
        ev.add("STATUS", "TENTATIVE")
    if fb == "OOF":
        ev.add("X-MICROSOFT-CDO-BUSYSTATUS", "OOF")
    if item.get("categories"):
        ev.add("CATEGORIES", ",".join(ical.escape_text(c) for c in item["categories"] if c))
    _person(ev, "ORGANIZER", item.get("organizer"))
    for role, key in (("REQ-PARTICIPANT", "required"), ("OPT-PARTICIPANT", "optional")):
        for a in item.get(key, []):
            _person(ev, "ATTENDEE", a, ROLE=role, PARTSTAT=PARTSTAT.get(a.get("response"), "NEEDS-ACTION"))
    if item.get("reminder_set"):
        alarm = ical.Component("VALARM")
        alarm.add("ACTION", "DISPLAY")
        alarm.add("DESCRIPTION", "Reminder")
        alarm.add("TRIGGER", ical.format_duration(-datetime.timedelta(minutes=item.get("reminder_minutes", 0))))
        ev.children.append(alarm)
    return ev


def _vtimezone(zone):
    wrapper = ical.parse("BEGIN:VCALENDAR\r\n" + "\r\n".join(zone.vtimezone_lines()) + "\r\nEND:VCALENDAR\r\n")
    return wrapper.children[0]


def calendar_text(master, exceptions, uid):
    """iCalendar text for an Exchange event: a single event, or a series with its exception items (parse_calendar_item dicts)."""
    zone = zone_of(master)
    cal = ical.Component("VCALENDAR")
    cal.add("VERSION", "2.0")
    cal.add("PRODID", PRODID)
    cal.add("CALSCALE", "GREGORIAN")
    zones = {}
    if zone and zone.iana != "UTC":
        zones[zone.iana] = zone
    ev = _vevent(master, uid, zone)
    events = [ev]
    if master.get("recurrence"):
        rule = rule_from_ews(master["recurrence"], zone)
        ev.add("RRULE", ical.format_rrule(rule))
        excluded = []
        for utc in master.get("deleted", []):
            if utc:
                excluded.append(_value(timeutil.parse_utc(utc), zone))
        overrides = []
        for ex in exceptions:
            original = ex.get("original_start") or ""
            if not original:
                continue
            rid = _value(timeutil.parse_utc(original), zone)
            if ex.get("is_cancelled"):
                excluded.append(rid)
            else:
                overrides.append(_vevent(ex, uid, zone, recurrence_id=rid))
        for value in excluded:
            text, params = ical.format_value(value)
            ev.add("EXDATE", text, **params)
        events.extend(overrides)
    for comp in zones.values():
        cal.children.append(_vtimezone(comp))
    cal.children.extend(events)
    return cal.text()


# -- iCalendar -> model ------------------------------------------------------------------------------------------------------------------------------

class Event(object):
    """What a client sent, in the terms Exchange needs. start/end are naive UTC datetimes (for all-day events: local midnight of the first and the day after the last)."""

    def __init__(self):
        self.uid = None
        self.summary = ""
        self.description = ""
        self.location = ""
        self.start = self.end = None
        self.all_day = False
        self.zone = None                # the Zone the event is expressed in (None: UTC)
        self.free_busy = "Busy"
        self.sensitivity = "Normal"
        self.reminder_minutes = None
        self.categories = []
        self.required = []
        self.optional = []
        self.rule = None                # iCalendar rule dict, masters only
        self.recurrence = None          # EWS recurrence dict, masters only
        self.excluded = []              # naive UTC datetimes of removed occurrences
        self.overrides = []             # Events with recurrence_id (naive UTC original start)
        self.recurrence_id = None
        self.cancelled = False


def _to_utc(value, zones, default_zone):
    if value.kind == "utc":
        return value.dt
    if value.kind == "floating":
        return default_zone.to_utc(value.dt)
    if value.kind == "date":
        return default_zone.to_utc(datetime.datetime(value.dt.year, value.dt.month, value.dt.day))
    zone = zones.get(value.tzid) or tzdata.lookup(value.tzid)
    if zone is None:
        raise Unsupported("the time zone {0!r} is not known to this bridge (known: Europe, US, a few Asian zones and UTC); use a listed zone or UTC".format(value.tzid))
    return zone.to_utc(value.dt)


def _vtimezone_zone(comp):
    """A Zone for a VTIMEZONE whose TZID is not in the table: only if its TZID names a known zone through a Windows/IANA name inside it."""
    return tzdata.resolve(comp.value("TZID"), comp.value("X-LIC-LOCATION"), comp.value("X-MICROSOFT-CDO-TZID"))


def _model(ev, zones, default_zone):
    out = Event()
    out.uid = ev.value("UID")
    out.summary = ical.unescape_text(ev.value("SUMMARY", ""))
    out.description = ical.unescape_text(ev.value("DESCRIPTION", ""))
    out.location = ical.unescape_text(ev.value("LOCATION", ""))
    ds = ev.get("DTSTART")
    if ds is None:
        raise Unsupported("an event without DTSTART")
    v_start = ical.prop_value(ds)
    out.all_day = v_start.kind == "date"
    de = ev.get("DTEND")
    if de is not None:
        v_end = ical.prop_value(de)
        if (v_end.kind == "date") != out.all_day:
            raise Unsupported("DTSTART and DTEND must both be dates or both be date-times")
    elif ev.get("DURATION") is not None:
        delta = ical.parse_duration(ev.value("DURATION"))
        v_end = ical.Value("date", v_start.dt + delta) if out.all_day else ical.Value(v_start.kind, v_start.dt + delta, v_start.tzid)
    else:
        v_end = ical.Value("date", v_start.dt + datetime.timedelta(days=1)) if out.all_day else v_start
    out.start, out.end = _to_utc(v_start, zones, default_zone), _to_utc(v_end, zones, default_zone)
    if out.end < out.start:
        raise Unsupported("the event ends before it starts")
    if out.all_day and out.end <= out.start:
        out.end = out.start + datetime.timedelta(days=1)
    out.zone = (zones.get(v_start.tzid) or tzdata.lookup(v_start.tzid)) if v_start.kind == "zoned" else (tzdata.UTC if v_start.kind == "utc" else default_zone)
    cls = ev.value("CLASS", "PUBLIC").upper()
    out.sensitivity = {"PRIVATE": "Private", "CONFIDENTIAL": "Confidential"}.get(cls, "Normal")
    transparent = ev.value("TRANSP", "OPAQUE").upper() == "TRANSPARENT"
    status = ev.value("STATUS", "").upper()
    busy = (ev.value("X-MICROSOFT-CDO-BUSYSTATUS") or "").upper()
    out.free_busy = "Free" if transparent else ("OOF" if busy == "OOF" else ("Tentative" if status == "TENTATIVE" or busy == "TENTATIVE" else "Busy"))
    out.cancelled = status == "CANCELLED"
    for alarm in ev.components("VALARM"):
        trig = alarm.get("TRIGGER")
        if trig is not None and alarm.value("ACTION", "DISPLAY").upper() in ("DISPLAY", "AUDIO") and trig.param("VALUE", "DURATION").upper() == "DURATION":
            related = trig.param("RELATED", "START").upper()
            delta = ical.parse_duration(trig.value)
            if related == "START" and delta <= datetime.timedelta(0):
                out.reminder_minutes = int(-delta.total_seconds() // 60)
                break
    for cats in ev.all("CATEGORIES"):
        out.categories.extend(ical.unescape_text(c) for c in re.split(r"(?<!\\),", cats.value) if c.strip())
    for att in ev.all("ATTENDEE"):
        addr = att.value[7:] if att.value.lower().startswith("mailto:") else ""
        if not addr:
            continue
        entry = {"name": att.param("CN", ""), "address": addr}
        (out.optional if att.param("ROLE", "REQ-PARTICIPANT").upper() == "OPT-PARTICIPANT" else out.required).append(entry)
    rid = ev.get("RECURRENCE-ID")
    if rid is not None:
        out.recurrence_id = _to_utc(ical.prop_value(rid), zones, default_zone)
    if ev.get("RRULE") is not None and rid is None:
        out.rule = ical.parse_rrule(ev.value("RRULE"))
        local_start = out.zone.to_local(out.start) if out.zone else out.start
        out.recurrence = recurrence_from_rule(out.rule, local_start.date(), out.zone)
        if ev.all("RDATE"):
            raise Unsupported("RDATE (extra single occurrences) is not supported")
        for ex in ev.all("EXDATE"):
            for value in ical.prop_values(ex):
                out.excluded.append(_to_utc(value, zones, default_zone) if value.kind != "date" else default_zone.to_utc(datetime.datetime.combine(value.dt, local_start.time())))
    return out


def parse_event(text, default_zone=None):
    """The Event for an iCalendar text (one UID: a master and, for a series, its overrides). Raises ical.ICalError for broken text, Unsupported for the rest."""
    default_zone = default_zone or tzdata.DEFAULT
    cal = ical.parse(text)
    if cal.name != "VCALENDAR":
        raise ical.ICalError("not a VCALENDAR")
    zones = {}
    for tz in cal.components("VTIMEZONE"):
        zone = _vtimezone_zone(tz)
        if zone:
            zones[tz.value("TZID")] = zone
    other = [c.name for c in cal.children if c.name not in ("VEVENT", "VTIMEZONE")]
    if other:
        raise Unsupported("this calendar only holds events, not {0}".format(", ".join(sorted(set(other)))))
    vevents = cal.components("VEVENT")
    if not vevents:
        raise Unsupported("no VEVENT in the data")
    if len({v.value("UID") for v in vevents}) != 1 or not vevents[0].value("UID"):
        raise Unsupported("one resource must hold exactly one UID")
    masters = [v for v in vevents if v.get("RECURRENCE-ID") is None]
    if len(masters) != 1:
        raise Unsupported("expected exactly one main VEVENT (without RECURRENCE-ID) per resource")
    master = _model(masters[0], zones, default_zone)
    for v in vevents:
        if v.get("RECURRENCE-ID") is not None:
            if master.rule is None:
                raise Unsupported("a RECURRENCE-ID override of an event that does not repeat")
            master.overrides.append(_model(v, zones, default_zone))
    return master

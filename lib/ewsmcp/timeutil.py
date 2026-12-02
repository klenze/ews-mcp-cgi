# SPDX-License-Identifier: GPL-2.0-or-later
"""Dates and times: EWS speaks UTC (ISO 8601 with a Z), people speak Berlin time.

Python 3.5 has neither zoneinfo nor datetime.fromisoformat, so the European summer-time rule (last Sunday of March
01:00 UTC to last Sunday of October 01:00 UTC) and the ISO parsing are done here.

Python-3.5-safe: no f-strings.
"""
import sys
if __name__ == "__main__":
    sys.exit("ewsmcp.timeutil is a library module, not a standalone script")

import datetime
import re

_ISO = re.compile(r"^(\d{4})-(\d\d)-(\d\d)(?:[T ](\d\d):(\d\d)(?::(\d\d))?(?:\.\d+)?)?\s*(Z|[+-]\d\d:?\d\d)?$")


def _last_sunday(year, month):
    d = datetime.date(year, month + 1, 1) - datetime.timedelta(days=1) if month < 12 else datetime.date(year, 12, 31)
    return d - datetime.timedelta(days=(d.weekday() + 1) % 7)


def berlin_offset_hours(utc):
    """1 in winter, 2 in summer, for a naive UTC datetime."""
    start = datetime.datetime.combine(_last_sunday(utc.year, 3), datetime.time(1, 0))
    end = datetime.datetime.combine(_last_sunday(utc.year, 10), datetime.time(1, 0))
    return 2 if start <= utc < end else 1


def parse_utc(text):
    """An EWS or ISO timestamp as a naive UTC datetime; ValueError if it is not one. Offsets other than Z are applied."""
    m = _ISO.match((text or "").strip())
    if not m:
        raise ValueError("not a date/time: {0!r}".format(text))
    y, mo, d, h, mi, s, zone = m.groups()
    dt = datetime.datetime(int(y), int(mo), int(d), int(h or 0), int(mi or 0), int(s or 0))
    if zone and zone != "Z":
        sign = 1 if zone[0] == "+" else -1
        digits = zone[1:].replace(":", "")
        dt -= sign * datetime.timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
    return dt


def to_berlin(text):
    """'2026-12-03T09:00:00Z' -> '2026-12-03 10:00' (Berlin time); '' for a missing or unparseable value."""
    try:
        dt = parse_utc(text)
    except ValueError:
        return ""
    return (dt + datetime.timedelta(hours=berlin_offset_hours(dt))).strftime("%Y-%m-%d %H:%M")


def berlin_to_utc(text):
    """Berlin local time 'YYYY-MM-DD' or 'YYYY-MM-DD HH:MM' (or with a T) -> naive UTC datetime. ValueError if it is not one.
    A text that carries its own zone (Z, +01:00) is converted from that zone instead."""
    m = _ISO.match((text or "").strip())
    if not m:
        raise ValueError("give a date or time like 2026-12-03 or 2026-12-03 14:30 (Berlin time), got {0!r}".format(text))
    if m.group(7):
        return parse_utc(text)
    local = parse_utc(text)
    utc = local - datetime.timedelta(hours=berlin_offset_hours(local - datetime.timedelta(hours=1)))
    if berlin_offset_hours(utc) != berlin_offset_hours(local - datetime.timedelta(hours=1)):    # across the changeover
        utc = local - datetime.timedelta(hours=berlin_offset_hours(utc))
    return utc


def iso_z(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def today_berlin():
    now = datetime.datetime.utcnow()
    return (now + datetime.timedelta(hours=berlin_offset_hours(now))).date()

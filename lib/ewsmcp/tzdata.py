# SPDX-License-Identifier: GPL-2.0-or-later
"""Time zones for the calendar: a small table of rule-based zones, enough to convert, and to write VTIMEZONE blocks.

Exchange names zones the Windows way ("W. Europe Standard Time"), CalDAV clients the IANA way ("Europe/Berlin"). Python 3.5 has no
zoneinfo, and a calendar bridge needs three things from a zone: its UTC offset at an instant, the UTC instant of a local wall-clock
time, and a VTIMEZONE text for the client. Zones are described by a standard offset, an optional daylight offset and one of two
rules: "EU" (last Sunday of March 01:00 UTC to last Sunday of October 01:00 UTC) or "US" (second Sunday of March 02:00 local standard
time to first Sunday of November 02:00 local daylight time). A zone that is not in the table is reported as unknown (None) and the caller
falls back to UTC, which is exact for single events and can drift by an hour across a daylight-saving change for a recurring one.

Python-3.5-safe: no f-strings.
"""
import sys
if __name__ == "__main__":
    sys.exit("ewsmcp.tzdata is a library module, not a standalone script")

import datetime

# windows id -> (canonical IANA name, standard offset minutes, daylight offset minutes or None, rule, (standard abbreviation, daylight abbreviation))
_ZONES = {
    "UTC": ("UTC", 0, None, None, ("UTC", "UTC")),
    "W. Europe Standard Time": ("Europe/Berlin", 60, 120, "EU", ("CET", "CEST")),
    "Central Europe Standard Time": ("Europe/Budapest", 60, 120, "EU", ("CET", "CEST")),
    "Central European Standard Time": ("Europe/Warsaw", 60, 120, "EU", ("CET", "CEST")),
    "Romance Standard Time": ("Europe/Paris", 60, 120, "EU", ("CET", "CEST")),
    "GMT Standard Time": ("Europe/London", 0, 60, "EU", ("GMT", "BST")),
    "GTB Standard Time": ("Europe/Bucharest", 120, 180, "EU", ("EET", "EEST")),
    "FLE Standard Time": ("Europe/Kiev", 120, 180, "EU", ("EET", "EEST")),
    "Russian Standard Time": ("Europe/Moscow", 180, None, None, ("MSK", "MSK")),
    "Turkey Standard Time": ("Europe/Istanbul", 180, None, None, ("+03", "+03")),
    "Pacific Standard Time": ("America/Los_Angeles", -480, -420, "US", ("PST", "PDT")),
    "Mountain Standard Time": ("America/Denver", -420, -360, "US", ("MST", "MDT")),
    "Central Standard Time": ("America/Chicago", -360, -300, "US", ("CST", "CDT")),
    "Eastern Standard Time": ("America/New_York", -300, -240, "US", ("EST", "EDT")),
    "India Standard Time": ("Asia/Kolkata", 330, None, None, ("IST", "IST")),
    "China Standard Time": ("Asia/Shanghai", 480, None, None, ("CST", "CST")),
    "Singapore Standard Time": ("Asia/Singapore", 480, None, None, ("+08", "+08")),
    "Tokyo Standard Time": ("Asia/Tokyo", 540, None, None, ("JST", "JST")),
    "Arabian Standard Time": ("Asia/Dubai", 240, None, None, ("+04", "+04")),
}

# IANA names that behave like one of the zones above (the canonical name of the entry is always accepted too)
_ALIASES = {
    "W. Europe Standard Time": ("Europe/Amsterdam", "Europe/Rome", "Europe/Vienna", "Europe/Zurich", "Europe/Stockholm", "Europe/Oslo", "Europe/Copenhagen", "Europe/Luxembourg",
                                "Europe/Malta", "Europe/Monaco", "Europe/San_Marino", "Europe/Vatican", "Europe/Andorra", "Europe/Vaduz", "Arctic/Longyearbyen", "Atlantic/Jan_Mayen"),
    "Central Europe Standard Time": ("Europe/Prague", "Europe/Bratislava", "Europe/Ljubljana", "Europe/Belgrade", "Europe/Podgorica", "Europe/Tirane"),
    "Central European Standard Time": ("Europe/Zagreb", "Europe/Sarajevo", "Europe/Skopje"),
    "Romance Standard Time": ("Europe/Brussels", "Europe/Madrid"),
    "GMT Standard Time": ("Europe/Dublin", "Europe/Lisbon", "Europe/Jersey", "Europe/Guernsey", "Europe/Isle_of_Man", "Atlantic/Canary", "Atlantic/Madeira", "Atlantic/Faroe"),
    "GTB Standard Time": ("Europe/Athens", "Asia/Nicosia"),
    "FLE Standard Time": ("Europe/Helsinki", "Europe/Kyiv", "Europe/Riga", "Europe/Sofia", "Europe/Tallinn", "Europe/Vilnius"),
    "Pacific Standard Time": ("America/Vancouver", "America/Tijuana"),
    "Mountain Standard Time": ("America/Edmonton", "America/Boise"),
    "Central Standard Time": ("America/Winnipeg", "America/Mexico_City"),
    "Eastern Standard Time": ("America/Toronto", "America/Detroit"),
    "UTC": ("Etc/UTC", "Etc/GMT", "GMT", "Z", "UCT", "Etc/UCT", "Etc/Zulu", "Zulu", "Universal", "Etc/Universal"),
    "India Standard Time": ("Asia/Calcutta",),
    "China Standard Time": ("Asia/Hong_Kong", "Asia/Taipei", "Asia/Macau"),
}

_by_name = {}
for _win, _row in _ZONES.items():
    _by_name[_win.lower()] = _win
    _by_name[_row[0].lower()] = _win
for _win, _names in _ALIASES.items():
    for _n in _names:
        _by_name[_n.lower()] = _win


class Zone(object):
    def __init__(self, windows_id):
        iana, std, dst, rule, abbr = _ZONES[windows_id]
        self.windows_id, self.iana, self.std, self.dst, self.rule, self.abbr = windows_id, iana, std, dst, rule, abbr

    def __repr__(self):
        return "Zone({0!r})".format(self.windows_id)

    # -- transitions -------------------------------------------------------------------------------------------------------------------

    def _transitions_utc(self, year):
        """(daylight starts, daylight ends) as naive UTC datetimes for a year, or None for a zone without daylight saving."""
        if self.rule == "EU":
            return (datetime.datetime.combine(_nth_sunday(year, 3, -1), datetime.time(1, 0)),
                    datetime.datetime.combine(_nth_sunday(year, 10, -1), datetime.time(1, 0)))
        if self.rule == "US":
            start = datetime.datetime.combine(_nth_sunday(year, 3, 2), datetime.time(2, 0)) - datetime.timedelta(minutes=self.std)
            end = datetime.datetime.combine(_nth_sunday(year, 11, 1), datetime.time(2, 0)) - datetime.timedelta(minutes=self.dst)
            return start, end
        return None

    def offset_at_utc(self, utc):
        """UTC offset in minutes at a naive UTC datetime."""
        tr = self._transitions_utc(utc.year)
        if tr is None:
            return self.std
        return self.dst if tr[0] <= utc < tr[1] else self.std

    def to_local(self, utc):
        return utc + datetime.timedelta(minutes=self.offset_at_utc(utc))

    def to_utc(self, local):
        """The UTC instant of a local wall-clock time. A time that does not exist (the hour skipped in spring) is read as if the clock had
        already changed; one that exists twice (autumn) is read as the first, daylight one."""
        tr = self._transitions_utc(local.year)
        if tr is None:
            return local - datetime.timedelta(minutes=self.std)
        as_dst = local - datetime.timedelta(minutes=self.dst)
        as_std = local - datetime.timedelta(minutes=self.std)
        if tr[0] <= as_dst < tr[1]:
            return as_dst
        if tr[0] <= as_std < tr[1]:
            return as_std            # in the skipped hour: dst reading falls outside, std reading falls inside
        return as_std

    # -- VTIMEZONE -----------------------------------------------------------------------------------------------------------------------

    def vtimezone_lines(self):
        """The lines of a VTIMEZONE component for this zone (no line folding)."""
        def off(minutes):
            sign = "+" if minutes >= 0 else "-"
            return "{0}{1:02d}{2:02d}".format(sign, abs(minutes) // 60, abs(minutes) % 60)
        lines = ["BEGIN:VTIMEZONE", "TZID:" + self.iana]
        if self.dst is None:
            lines += ["BEGIN:STANDARD", "TZOFFSETFROM:" + off(self.std), "TZOFFSETTO:" + off(self.std), "TZNAME:" + self.abbr[0], "DTSTART:19700101T000000", "END:STANDARD"]
        elif self.rule == "EU":
            lines += ["BEGIN:DAYLIGHT", "TZOFFSETFROM:" + off(self.std), "TZOFFSETTO:" + off(self.dst), "TZNAME:" + self.abbr[1], "DTSTART:" + self._eu_start(),
                      "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU", "END:DAYLIGHT",
                      "BEGIN:STANDARD", "TZOFFSETFROM:" + off(self.dst), "TZOFFSETTO:" + off(self.std), "TZNAME:" + self.abbr[0], "DTSTART:" + self._eu_end(),
                      "RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU", "END:STANDARD"]
        else:
            lines += ["BEGIN:DAYLIGHT", "TZOFFSETFROM:" + off(self.std), "TZOFFSETTO:" + off(self.dst), "TZNAME:" + self.abbr[1], "DTSTART:19700308T020000",
                      "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU", "END:DAYLIGHT",
                      "BEGIN:STANDARD", "TZOFFSETFROM:" + off(self.dst), "TZOFFSETTO:" + off(self.std), "TZNAME:" + self.abbr[0], "DTSTART:19701101T020000",
                      "RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU", "END:STANDARD"]
        lines.append("END:VTIMEZONE")
        return lines

    def _eu_start(self):
        # local standard time at 01:00 UTC on the last Sunday of March (the first date in 1970 that fits is only a seed for the rule)
        return "19700329T{0:02d}0000".format((60 + self.std) // 60 % 24)

    def _eu_end(self):
        return "19701025T{0:02d}0000".format((60 + self.dst) // 60 % 24)


def _nth_sunday(year, month, n):
    """The n-th Sunday of a month (n = -1: the last one)."""
    if n > 0:
        first = datetime.date(year, month, 1)
        return first + datetime.timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))
    last = (datetime.date(year, month + 1, 1) if month < 12 else datetime.date(year + 1, 1, 1)) - datetime.timedelta(days=1)
    return last - datetime.timedelta(days=(last.weekday() + 1) % 7)


def lookup(name):
    """A Zone for a Windows id or an IANA name (any case), or None if it is not in the table."""
    win = _by_name.get((name or "").strip().lower())
    return Zone(win) if win else None


# Exchange fills the time zone id inconsistently: a Windows id, a display name, an Outlook "tzone://" URL, nothing, or junk. Display names are matched
# by their city names (the Windows list is stable): the first entry whose key is a substring wins.
_DISPLAY = (
    ("coordinated universal time", "UTC"), ("tzone://microsoft/utc", "UTC"), ("amsterdam, berlin", "W. Europe Standard Time"), ("brussels, copenhagen", "Romance Standard Time"),
    ("belgrade, bratislava", "Central Europe Standard Time"), ("sarajevo, skopje", "Central European Standard Time"), ("dublin, edinburgh, lisbon", "GMT Standard Time"),
    ("athens, bucharest", "GTB Standard Time"), ("helsinki, kyiv", "FLE Standard Time"), ("helsinki, kiev", "FLE Standard Time"), ("moscow", "Russian Standard Time"),
    ("istanbul", "Turkey Standard Time"), ("pacific time", "Pacific Standard Time"), ("mountain time (us", "Mountain Standard Time"), ("central time (us", "Central Standard Time"),
    ("eastern time (us", "Eastern Standard Time"), ("chennai, kolkata", "India Standard Time"), ("beijing, chongqing", "China Standard Time"), ("osaka, sapporo, tokyo", "Tokyo Standard Time"),
    ("singapore", "Singapore Standard Time"), ("abu dhabi", "Arabian Standard Time"),
)


def resolve(*names):
    """The Zone for the first of several descriptions (a time zone element's Id, Name, ...) that names a known zone, else None."""
    for name in names:
        zone = lookup(name)
        if zone:
            return zone
    for name in names:
        low = (name or "").strip().lower()
        for key, win in _DISPLAY:
            if key in low:
                return Zone(win)
    return None


UTC = Zone("UTC")
DEFAULT = Zone("W. Europe Standard Time")

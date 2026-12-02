# SPDX-License-Identifier: GPL-2.0-or-later
"""Tests for ewsmcp.calconv (Exchange items <-> iCalendar)."""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
from ewsmcp import calconv, ical, tzdata  # noqa: E402

BERLIN = {"tz_id": "W. Europe Standard Time", "tz_name": "(UTC+01:00) Amsterdam, Berlin"}


def item(**kw):
    d = {"subject": "Meeting", "start": "2026-03-10T09:00:00Z", "end": "2026-03-10T10:00:00Z", "all_day": False, "sensitivity": "Normal",
         "free_busy": "Busy", "reminder_set": True, "reminder_minutes": 15, "required": [], "optional": [], "sequence": 0,
         "created": "2026-01-01T08:00:00Z", "last_modified": "2026-01-02T08:00:00Z", "location": "", "body": ""}
    d.update(BERLIN)
    d.update(kw)
    return d


def reparse(text):
    return calconv.parse_event(text)


class RuleTests(unittest.TestCase):
    Z = tzdata.DEFAULT

    def roundtrip(self, rec):
        rule = calconv.rule_from_ews(rec, self.Z)
        rule = ical.parse_rrule(ical.format_rrule(rule))
        back = calconv.recurrence_from_rule(rule, datetime.date(2026, 3, 10), self.Z)
        return rule, back

    def test_daily_numbered(self):
        rec = {"pattern": "Daily", "interval": 2, "range": {"type": "Numbered", "count": 5}}
        rule, back = self.roundtrip(rec)
        self.assertEqual(rule["FREQ"], "DAILY")
        self.assertEqual(back["interval"], 2)
        self.assertEqual(back["range"]["count"], 5)

    def test_weekly_days(self):
        rec = {"pattern": "Weekly", "interval": 1, "days": ["Monday", "Thursday"], "first_day": "Monday", "range": {"type": "NoEnd"}}
        rule, back = self.roundtrip(rec)
        self.assertEqual(rule["BYDAY"], [(0, "MO"), (0, "TH")])
        self.assertEqual(back["days"], ["Monday", "Thursday"])
        self.assertEqual(back["range"]["type"], "NoEnd")

    def test_monthly_absolute_and_relative(self):
        _r, back = self.roundtrip({"pattern": "AbsoluteMonthly", "interval": 3, "day_of_month": 15, "range": {"type": "NoEnd"}})
        self.assertEqual((back["pattern"], back["day_of_month"], back["interval"]), ("AbsoluteMonthly", 15, 3))
        _r, back = self.roundtrip({"pattern": "RelativeMonthly", "interval": 1, "days": ["Thursday"], "index": "Third", "range": {"type": "NoEnd"}})
        self.assertEqual((back["pattern"], back["days"], back["index"]), ("RelativeMonthly", ["Thursday"], "Third"))
        _r, back = self.roundtrip({"pattern": "RelativeMonthly", "interval": 1, "days": ["Weekday"], "index": "Last", "range": {"type": "NoEnd"}})
        self.assertEqual((back["days"], back["index"]), (["Weekday"], "Last"))

    def test_yearly(self):
        _r, back = self.roundtrip({"pattern": "AbsoluteYearly", "interval": 1, "month": "May", "day_of_month": 4, "range": {"type": "NoEnd"}})
        self.assertEqual((back["pattern"], back["month"], back["day_of_month"]), ("AbsoluteYearly", "May", 4))
        _r, back = self.roundtrip({"pattern": "RelativeYearly", "interval": 1, "month": "November", "days": ["Friday"], "index": "Fourth", "range": {"type": "NoEnd"}})
        self.assertEqual((back["month"], back["days"], back["index"]), ("November", ["Friday"], "Fourth"))

    def test_end_date(self):
        rec = {"pattern": "Daily", "interval": 1, "range": {"type": "EndDate", "end": "2026-04-01"}}
        rule, back = self.roundtrip(rec)
        self.assertIn("UNTIL", rule)
        self.assertEqual(back["range"]["end"], "2026-04-01")

    def test_unsupported(self):
        for text in ("FREQ=DAILY;BYDAY=MO", "FREQ=YEARLY;INTERVAL=2", "FREQ=MONTHLY;BYMONTHDAY=1,15", "FREQ=WEEKLY;BYDAY=1MO", "FREQ=MONTHLY;BYDAY=MO,WE;BYSETPOS=1"):
            with self.assertRaises(calconv.Unsupported, msg=text):
                calconv.recurrence_from_rule(ical.parse_rrule(text), datetime.date(2026, 3, 10), self.Z)

    def test_weekly_defaults_to_start_weekday(self):
        back = calconv.recurrence_from_rule(ical.parse_rrule("FREQ=WEEKLY"), datetime.date(2026, 3, 10), self.Z)
        self.assertEqual(back["days"], ["Tuesday"])


class ExportTests(unittest.TestCase):
    def test_single_event(self):
        text = calconv.calendar_text(item(location="Room 1", body="Line1\r\nLine2", organizer={"name": "Boss", "address": "b@x.org"},
                                          required=[{"name": "A", "address": "a@x.org", "response": "Accept"}]), [], "uid-1")
        cal = ical.parse(text)
        ev = cal.components("VEVENT")[0]
        self.assertEqual(ev.value("UID"), "uid-1")
        self.assertEqual(ev.get("DTSTART").param("TZID"), "Europe/Berlin")
        self.assertEqual(ev.value("DTSTART"), "20260310T100000")
        self.assertEqual(ev.value("DTEND"), "20260310T110000")
        self.assertEqual(ical.unescape_text(ev.value("DESCRIPTION")), "Line1\nLine2")
        self.assertEqual(ev.get("ATTENDEE").param("PARTSTAT"), "ACCEPTED")
        self.assertEqual(len(cal.components("VTIMEZONE")), 1)
        self.assertEqual(ev.components("VALARM")[0].value("TRIGGER"), "-PT15M")

    def test_all_day(self):
        text = calconv.calendar_text(item(all_day=True, start="2026-03-09T23:00:00Z", end="2026-03-10T23:00:00Z"), [], "u")
        ev = ical.parse(text).components("VEVENT")[0]
        self.assertEqual(ev.get("DTSTART").param("VALUE"), "DATE")
        self.assertEqual(ev.value("DTSTART"), "20260310")
        self.assertEqual(ev.value("DTEND"), "20260311")

    def test_unknown_zone_is_utc(self):
        text = calconv.calendar_text(item(tz_id="Mars Standard Time", tz_name="nowhere"), [], "u")
        ev = ical.parse(text).components("VEVENT")[0]
        self.assertTrue(ev.value("DTSTART").endswith("Z"))

    def test_series_with_exceptions(self):
        master = item(recurrence={"pattern": "Weekly", "interval": 1, "days": ["Tuesday"], "first_day": "Monday", "range": {"type": "NoEnd"}},
                      deleted=["2026-03-17T09:00:00Z"])
        cancelled = item(original_start="2026-03-24T09:00:00Z", is_cancelled=True)
        moved = item(original_start="2026-03-31T09:00:00Z", start="2026-04-01T09:00:00Z", end="2026-04-01T10:00:00Z", subject="Moved")
        cal = ical.parse(calconv.calendar_text(master, [cancelled, moved], "s"))
        evs = cal.components("VEVENT")
        self.assertEqual(len(evs), 2)
        self.assertEqual(len(evs[0].all("EXDATE")), 2)
        self.assertEqual(evs[1].value("RECURRENCE-ID"), "20260331T110000")
        self.assertEqual(evs[1].value("SUMMARY"), "Moved")

    def test_private_and_free(self):
        ev = ical.parse(calconv.calendar_text(item(sensitivity="Private", free_busy="Free"), [], "u")).components("VEVENT")[0]
        self.assertEqual(ev.value("CLASS"), "PRIVATE")
        self.assertEqual(ev.value("TRANSP"), "TRANSPARENT")


CLIENT = """BEGIN:VCALENDAR\r
VERSION:2.0\r
PRODID:-//Android//EN\r
BEGIN:VTIMEZONE\r
TZID:Europe/Berlin\r
BEGIN:STANDARD\r
DTSTART:19701025T030000\r
RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU\r
TZOFFSETFROM:+0200\r
TZOFFSETTO:+0100\r
END:STANDARD\r
BEGIN:DAYLIGHT\r
DTSTART:19700329T020000\r
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU\r
TZOFFSETFROM:+0100\r
TZOFFSETTO:+0200\r
END:DAYLIGHT\r
END:VTIMEZONE\r
BEGIN:VEVENT\r
UID:abc@phone\r
DTSTAMP:20260301T080000Z\r
DTSTART;TZID=Europe/Berlin:20260707T090000\r
DTEND;TZID=Europe/Berlin:20260707T100000\r
SUMMARY:Dentist\\, 2nd visit\r
LOCATION:Town\r
RRULE:FREQ=WEEKLY;COUNT=3;BYDAY=TU\r
EXDATE;TZID=Europe/Berlin:20260714T090000\r
BEGIN:VALARM\r
ACTION:DISPLAY\r
TRIGGER:-PT30M\r
END:VALARM\r
END:VEVENT\r
BEGIN:VEVENT\r
UID:abc@phone\r
DTSTAMP:20260301T080000Z\r
RECURRENCE-ID;TZID=Europe/Berlin:20260721T090000\r
DTSTART;TZID=Europe/Berlin:20260721T110000\r
DTEND;TZID=Europe/Berlin:20260721T120000\r
SUMMARY:Dentist later\r
END:VEVENT\r
END:VCALENDAR\r
"""


class ImportTests(unittest.TestCase):
    def test_client_series(self):
        e = reparse(CLIENT)
        self.assertEqual(e.uid, "abc@phone")
        self.assertEqual(e.summary, "Dentist, 2nd visit")
        self.assertEqual(e.start, datetime.datetime(2026, 7, 7, 7, 0))      # CEST = UTC+2
        self.assertEqual(e.end, datetime.datetime(2026, 7, 7, 8, 0))
        self.assertEqual(e.reminder_minutes, 30)
        self.assertEqual(e.recurrence["pattern"], "Weekly")
        self.assertEqual(e.recurrence["range"]["count"], 3)
        self.assertEqual(e.excluded, [datetime.datetime(2026, 7, 14, 7, 0)])
        self.assertEqual(len(e.overrides), 1)
        self.assertEqual(e.overrides[0].recurrence_id, datetime.datetime(2026, 7, 21, 7, 0))
        self.assertEqual(e.overrides[0].start, datetime.datetime(2026, 7, 21, 9, 0))

    def test_all_day(self):
        e = reparse("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:x\r\nDTSTART;VALUE=DATE:20260310\r\nDTEND;VALUE=DATE:20260312\r\nSUMMARY:Trip\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
        self.assertTrue(e.all_day)
        self.assertEqual(e.start, datetime.datetime(2026, 3, 9, 23, 0))
        self.assertEqual(e.end, datetime.datetime(2026, 3, 11, 23, 0))

    def test_utc_and_floating_and_duration(self):
        e = reparse("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:x\r\nDTSTART:20260310T080000Z\r\nDURATION:PT90M\r\nSUMMARY:a\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
        self.assertEqual(e.end - e.start, datetime.timedelta(minutes=90))
        e = reparse("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:x\r\nDTSTART:20260310T080000\r\nDTEND:20260310T090000\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
        self.assertEqual(e.start, datetime.datetime(2026, 3, 10, 7, 0))

    def test_unsupported(self):
        base = "BEGIN:VCALENDAR\r\n{0}END:VCALENDAR\r\n"
        cases = [
            "BEGIN:VTODO\r\nUID:x\r\nEND:VTODO\r\n",
            "BEGIN:VEVENT\r\nUID:x\r\nSUMMARY:no start\r\nEND:VEVENT\r\n",
            "BEGIN:VEVENT\r\nUID:x\r\nDTSTART;TZID=Mars/Base:20260310T080000\r\nEND:VEVENT\r\n",
            "BEGIN:VEVENT\r\nUID:x\r\nDTSTART:20260310T080000Z\r\nDTEND:20260310T070000Z\r\nEND:VEVENT\r\n",
            "BEGIN:VEVENT\r\nUID:x\r\nDTSTART:20260310T080000Z\r\nRRULE:FREQ=DAILY\r\nRDATE:20260320T080000Z\r\nEND:VEVENT\r\n",
            "BEGIN:VEVENT\r\nUID:x\r\nDTSTART:20260310T080000Z\r\nEND:VEVENT\r\nBEGIN:VEVENT\r\nUID:y\r\nDTSTART:20260310T080000Z\r\nEND:VEVENT\r\n",
            "BEGIN:VEVENT\r\nUID:x\r\nRECURRENCE-ID:20260310T080000Z\r\nDTSTART:20260310T080000Z\r\nEND:VEVENT\r\n",
        ]
        for body in cases:
            with self.assertRaises(calconv.Unsupported, msg=body):
                reparse(base.format(body))

    def test_garbage(self):
        with self.assertRaises(ical.ICalError):
            reparse("hello")

    def test_export_import_roundtrip(self):
        master = item(recurrence={"pattern": "Weekly", "interval": 2, "days": ["Tuesday", "Friday"], "first_day": "Monday", "range": {"type": "Numbered", "count": 8}},
                      deleted=["2026-03-13T09:00:00Z"], subject="Round", location="L")
        e = reparse(calconv.calendar_text(master, [], "rt"))
        self.assertEqual((e.summary, e.location, e.reminder_minutes), ("Round", "L", 15))
        self.assertEqual(e.start, datetime.datetime(2026, 3, 10, 9, 0))
        self.assertEqual(e.recurrence["days"], ["Tuesday", "Friday"])
        self.assertEqual(e.recurrence["interval"], 2)
        self.assertEqual(e.excluded, [datetime.datetime(2026, 3, 13, 9, 0)])


if __name__ == "__main__":
    unittest.main()

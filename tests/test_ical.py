#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""iCalendar parsing and writing: folding, escaping, parameters, values, durations, recurrence rules.

    python3 tests/test_ical.py
"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib"))

from ewsmcp import ical  # noqa: E402

SAMPLE = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Test//EN\r\nBEGIN:VEVENT\r\nUID:abc@example.org\r\nDTSTAMP:20261201T100000Z\r\n"
          "DTSTART;TZID=Europe/Berlin:20261203T143000\r\nDTEND;TZID=Europe/Berlin:20261203T153000\r\nSUMMARY:Planning\\, part 1\; \\\\ done\r\n"
          "DESCRIPTION:line one\\nline two\r\nATTENDEE;CN=\"Doe, Jane\";PARTSTAT=ACCEPTED:mailto:jane@example.org\r\n"
          "BEGIN:VALARM\r\nTRIGGER:-PT15M\r\nACTION:DISPLAY\r\nEND:VALARM\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")


class ParseTests(unittest.TestCase):
    def test_a_realistic_event(self):
        cal = ical.parse(SAMPLE)
        self.assertEqual((cal.name, cal.value("VERSION")), ("VCALENDAR", "2.0"))
        ev = cal.components("VEVENT")[0]
        self.assertEqual(ev.value("UID"), "abc@example.org")
        self.assertEqual(ical.unescape_text(ev.value("SUMMARY")), "Planning, part 1; \\ done")
        self.assertEqual(ical.unescape_text(ev.value("DESCRIPTION")), "line one\nline two")
        self.assertEqual(ical.prop_value(ev.get("DTSTART")), ical.Value("zoned", datetime.datetime(2026, 12, 3, 14, 30), "Europe/Berlin"))
        att = ev.get("ATTENDEE")
        self.assertEqual((att.param("CN"), att.param("partstat"), att.value), ("Doe, Jane", "ACCEPTED", "mailto:jane@example.org"))
        self.assertEqual(ev.components("VALARM")[0].value("TRIGGER"), "-PT15M")

    def test_unfolding_including_tabs_and_lf_only(self):
        text = "BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:abc\n def\n\tghi\nEND:VEVENT\nEND:VCALENDAR\n"
        self.assertEqual(ical.parse(text).components("VEVENT")[0].value("SUMMARY"), "abcdefghi")

    def test_parameters_with_colons_and_commas_in_quotes(self):
        line = 'ATTENDEE;CN="a:b,c";ROLE=REQ-PARTICIPANT:mailto:x@example.org'
        prop = ical._parse_line(line)
        self.assertEqual((prop.param("CN"), prop.param("ROLE"), prop.value), ("a:b,c", "REQ-PARTICIPANT", "mailto:x@example.org"))

    def test_values_that_contain_colons(self):
        prop = ical._parse_line("DESCRIPTION:Meeting at 10:30: bring URL http://example.org/x")
        self.assertEqual(prop.value, "Meeting at 10:30: bring URL http://example.org/x")

    def test_garbage_is_refused(self):
        for bad in ("", "hello", "BEGIN:VCALENDAR\nEND:VEVENT\n", "BEGIN:VCALENDAR\nSUMMARY\nEND:VCALENDAR\n", "BEGIN:VCALENDAR\n", "SUMMARY:x\n",
                    "BEGIN:VCALENDAR\nEND:VCALENDAR\nBEGIN:VCALENDAR\nEND:VCALENDAR\n", 'BEGIN:VCALENDAR\nX;A="b:c\nEND:VCALENDAR\n'):
            with self.assertRaises(ical.ICalError, msg=repr(bad)):
                ical.parse(bad)


class WriteTests(unittest.TestCase):
    def test_round_trip(self):
        cal = ical.parse(SAMPLE)
        again = ical.parse(cal.text())
        self.assertEqual(again.text(), cal.text())
        self.assertTrue(cal.text().endswith("\r\n"))
        self.assertNotIn("\n", cal.text().replace("\r\n", ""))

    def test_folding_never_exceeds_75_octets_and_does_not_split_characters(self):
        for text in ("x" * 200, "\u00e4" * 100, "\u20ac" * 70, "a" + "\U0001F600" * 40, "ab\u00e4" * 50):
            comp = ical.Component("VEVENT").add("SUMMARY", text)
            raw = comp.text()
            for line in raw.split("\r\n"):
                self.assertLessEqual(len(line.encode("utf-8")), 75, line[:20])
            self.assertEqual(ical.parse("BEGIN:VCALENDAR\r\n" + raw + "END:VCALENDAR\r\n").components("VEVENT")[0].value("SUMMARY"), text)

    def test_escape_text(self):
        self.assertEqual(ical.escape_text("a,b;c\\d\ne\r\nf"), "a\\,b\;c\\\\d\\ne\\nf")
        for s in ("plain", "a,b;c\\d\ne", "trailing backslash \\", "\\n literal", ""):
            self.assertEqual(ical.unescape_text(ical.escape_text(s)), s)

    def test_parameters_are_quoted_when_needed(self):
        prop = ical.Prop("ATTENDEE", "mailto:x@example.org", {"CN": "Doe, Jane", "ROLE": "CHAIR"})
        self.assertEqual(ical.format_property(prop), 'ATTENDEE;CN="Doe, Jane";ROLE=CHAIR:mailto:x@example.org')
        self.assertEqual(ical._parse_line(ical.format_property(prop)).param("CN"), "Doe, Jane")


class ValueTests(unittest.TestCase):
    def test_dates_and_times(self):
        self.assertEqual(ical.parse_value("20261203"), ical.Value("date", datetime.date(2026, 12, 3)))
        self.assertEqual(ical.parse_value("20261203T143000Z"), ical.Value("utc", datetime.datetime(2026, 12, 3, 14, 30)))
        self.assertEqual(ical.parse_value("20261203T143000"), ical.Value("floating", datetime.datetime(2026, 12, 3, 14, 30)))
        self.assertEqual(ical.parse_value("20261203T143000", "Europe/Berlin").tzid, "Europe/Berlin")
        self.assertEqual(ical.parse_value("20261203T143060Z").dt.second, 59, "a leap second is clamped")
        for bad in ("", "2026-12-03", "20261303", "20261203T25", "20261203T256000Z"):
            with self.assertRaises(ical.ICalError, msg=bad):
                ical.parse_value(bad)

    def test_property_values_and_lists(self):
        ev = ical.parse("BEGIN:VCALENDAR\nBEGIN:VEVENT\nDTSTART;VALUE=DATE:20261225\nEXDATE;TZID=Europe/Berlin:20261201T090000,20261208T090000\nEND:VEVENT\nEND:VCALENDAR\n").components("VEVENT")[0]
        self.assertEqual(ical.prop_value(ev.get("DTSTART")).kind, "date")
        ex = ical.prop_values(ev.get("EXDATE"))
        self.assertEqual([v.dt.day for v in ex], [1, 8])
        self.assertEqual(ex[0].tzid, "Europe/Berlin")

    def test_format_value(self):
        self.assertEqual(ical.format_value(ical.Value("date", datetime.date(2026, 12, 3))), ("20261203", {"VALUE": "DATE"}))
        self.assertEqual(ical.format_value(ical.Value("utc", datetime.datetime(2026, 12, 3, 14, 30))), ("20261203T143000Z", {}))
        self.assertEqual(ical.format_value(ical.Value("zoned", datetime.datetime(2026, 12, 3, 14, 30), "Europe/Berlin")), ("20261203T143000", {"TZID": "Europe/Berlin"}))

    def test_durations(self):
        T = datetime.timedelta
        for text, td in (("PT15M", T(minutes=15)), ("-PT15M", T(minutes=-15)), ("P1D", T(days=1)), ("PT1H30M", T(hours=1, minutes=30)), ("P1W", T(weeks=1)),
                         ("P1DT2H", T(days=1, hours=2)), ("PT0S", T(0)), ("+PT5M", T(minutes=5))):
            self.assertEqual(ical.parse_duration(text), td, text)
        for td in (T(minutes=15), T(minutes=-15), T(days=1), T(hours=1, minutes=30), T(0), T(days=2, hours=3, minutes=4, seconds=5)):
            self.assertEqual(ical.parse_duration(ical.format_duration(td)), td)
        for bad in ("", "P", "PT", "15M", "PT1X", "garbage"):
            with self.assertRaises(ical.ICalError, msg=bad):
                ical.parse_duration(bad)


class RuleTests(unittest.TestCase):
    def test_parse_and_format(self):
        for text in ("FREQ=WEEKLY;INTERVAL=2;BYDAY=FR;WKST=MO;UNTIL=20270424T215959Z", "FREQ=DAILY;COUNT=10", "FREQ=MONTHLY;BYMONTHDAY=15", "FREQ=MONTHLY;BYDAY=-1FR",
                     "FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1", "FREQ=YEARLY;BYMONTH=12;BYMONTHDAY=24", "FREQ=YEARLY;BYMONTH=11;BYDAY=4TH", "FREQ=WEEKLY;BYDAY=MO,WE,FR"):
            rule = ical.parse_rrule(text)
            self.assertEqual(ical.parse_rrule(ical.format_rrule(rule)), rule, text)
        rule = ical.parse_rrule("FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,FR;UNTIL=20270424T215959Z")
        self.assertEqual((rule["FREQ"], rule["INTERVAL"], rule["BYDAY"], rule["UNTIL"].kind), ("WEEKLY", 2, [(0, "MO"), (0, "FR")], "utc"))
        self.assertEqual(ical.parse_rrule("FREQ=MONTHLY;BYDAY=-1FR")["BYDAY"], [(-1, "FR")])
        self.assertEqual(ical.format_rrule({"FREQ": "WEEKLY", "INTERVAL": 1, "BYDAY": [(0, "FR")]}), "FREQ=WEEKLY;BYDAY=FR")

    def test_unsupported_or_broken_rules_are_refused(self):
        for bad in ("", "BYDAY=MO", "FREQ=HOURLY", "FREQ=WEEKLY;BYHOUR=9", "FREQ=WEEKLY;COUNT=2;UNTIL=20270101T000000Z", "FREQ=WEEKLY;INTERVAL=0", "FREQ=WEEKLY;BYDAY=XX",
                    "FREQ=WEEKLY;WKST=XX", "FREQ=WEEKLY;COUNT=x", "garbage"):
            with self.assertRaises(ical.ICalError, msg=bad):
                ical.parse_rrule(bad)


if __name__ == "__main__":
    unittest.main()

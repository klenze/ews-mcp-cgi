#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The time zone table: lookups, offsets at the exact transition instants, wall-clock to UTC, VTIMEZONE text.

    python3 tests/test_tzdata.py
"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib"))

from ewsmcp import tzdata as z  # noqa: E402

D = datetime.datetime


class LookupTests(unittest.TestCase):
    def test_windows_and_iana_names_any_case(self):
        for name in ("W. Europe Standard Time", "w. europe standard time", "Europe/Berlin", "europe/berlin", "Europe/Vienna", "Europe/Zurich", "Arctic/Longyearbyen"):
            self.assertEqual(z.lookup(name).windows_id, "W. Europe Standard Time", name)
        self.assertEqual(z.lookup("Europe/London").windows_id, "GMT Standard Time")
        self.assertEqual(z.lookup("America/New_York").windows_id, "Eastern Standard Time")
        self.assertEqual(z.lookup("Etc/UTC").windows_id, "UTC")
        self.assertEqual(z.lookup("  Europe/Berlin ").iana, "Europe/Berlin")

    def test_unknown_names_are_none(self):
        for name in ("", None, "Mars/Base", "Customized Time Zone", "Europe"):
            self.assertIsNone(z.lookup(name))

    def test_every_alias_resolves_to_a_zone_with_a_canonical_name(self):
        for table_name in z._by_name:
            zone = z.lookup(table_name)
            self.assertIsNotNone(zone)
            self.assertEqual(z.lookup(zone.iana).windows_id, zone.windows_id)


class ResolveTests(unittest.TestCase):
    def test_what_exchange_really_sends(self):
        cases = [(("W. Europe Standard Time", ""), "W. Europe Standard Time"),
                 (("", "W. Europe Standard Time"), "W. Europe Standard Time"),                       # a recurring master: empty Id, the id in Name
                 (("(UTC+01:00) Amsterdam, Berlin, Bern, Rome, Stockholm, Vienna", ""), "W. Europe Standard Time"),
                 (("Central Europe Standard Time", "(UTC+01:00) Belgrade, Bratislava, Budapest, Ljubljana, Prague"), "Central Europe Standard Time"),
                 (("Romance Standard Time", "(UTC+01:00) Brussels, Copenhagen, Madrid, Paris"), "Romance Standard Time"),
                 (("tzone://Microsoft/Utc", "UTC"), "UTC"), (("(UTC) Coordinated Universal Time", ""), "UTC"),
                 (("(UTC-05:00) Eastern Time (US & Canada)", ""), "Eastern Standard Time"), (("Europe/Berlin", None), "W. Europe Standard Time")]
        for names, windows in cases:
            self.assertEqual(z.resolve(*names).windows_id, windows, names)

    def test_junk_is_unknown(self):
        for names in ((" 1", ""), ("", ""), (None, None), ("Customized Time Zone", ""), ("(UTC+09:30) Adelaide", "")):
            self.assertIsNone(z.resolve(*names), names)

    def test_exact_names_win_over_display_matching(self):
        self.assertEqual(z.resolve("Pacific Standard Time", "(UTC+01:00) Amsterdam, Berlin").windows_id, "Pacific Standard Time")


class OffsetTests(unittest.TestCase):
    def test_europe_changes_at_01_00_utc(self):
        b = z.lookup("Europe/Berlin")
        self.assertEqual([b.offset_at_utc(D(2026, 3, 29, 0, 59, 59)), b.offset_at_utc(D(2026, 3, 29, 1, 0, 0))], [60, 120])
        self.assertEqual([b.offset_at_utc(D(2026, 10, 25, 0, 59, 59)), b.offset_at_utc(D(2026, 10, 25, 1, 0, 0))], [120, 60])
        self.assertEqual([b.offset_at_utc(D(2027, 3, 28, 1, 0, 0)), b.offset_at_utc(D(2027, 10, 31, 1, 0, 0))], [120, 60])
        lon = z.lookup("Europe/London")
        self.assertEqual([lon.offset_at_utc(D(2026, 1, 15)), lon.offset_at_utc(D(2026, 7, 15))], [0, 60])
        self.assertEqual([lon.offset_at_utc(D(2026, 3, 29, 0, 59)), lon.offset_at_utc(D(2026, 3, 29, 1, 0))], [0, 60])

    def test_us_changes_at_2_local(self):
        ny = z.lookup("America/New_York")
        self.assertEqual([ny.offset_at_utc(D(2026, 3, 8, 6, 59)), ny.offset_at_utc(D(2026, 3, 8, 7, 0))], [-300, -240])
        self.assertEqual([ny.offset_at_utc(D(2026, 11, 1, 5, 59)), ny.offset_at_utc(D(2026, 11, 1, 6, 0))], [-240, -300])
        la = z.lookup("America/Los_Angeles")
        self.assertEqual([la.offset_at_utc(D(2026, 3, 8, 9, 59)), la.offset_at_utc(D(2026, 3, 8, 10, 0))], [-480, -420])
        self.assertEqual([la.offset_at_utc(D(2026, 11, 1, 8, 59)), la.offset_at_utc(D(2026, 11, 1, 9, 0))], [-420, -480])

    def test_zones_without_daylight_saving(self):
        for name, minutes in (("UTC", 0), ("Asia/Tokyo", 540), ("Asia/Kolkata", 330), ("Europe/Moscow", 180)):
            zone = z.lookup(name)
            self.assertEqual([zone.offset_at_utc(D(2026, 1, 1)), zone.offset_at_utc(D(2026, 7, 1))], [minutes, minutes], name)


class WallClockTests(unittest.TestCase):
    def test_berlin(self):
        b = z.lookup("Europe/Berlin")
        cases = [(D(2026, 12, 3, 14, 30), D(2026, 12, 3, 13, 30)), (D(2026, 7, 1, 14, 30), D(2026, 7, 1, 12, 30)),
                 (D(2026, 3, 29, 1, 30), D(2026, 3, 29, 0, 30)), (D(2026, 3, 29, 3, 30), D(2026, 3, 29, 1, 30)),
                 (D(2026, 3, 29, 2, 30), D(2026, 3, 29, 1, 30)),      # does not exist: read as 03:30 summer time
                 (D(2026, 10, 25, 1, 30), D(2026, 10, 24, 23, 30)), (D(2026, 10, 25, 2, 30), D(2026, 10, 25, 0, 30)),   # exists twice: the first
                 (D(2026, 10, 25, 3, 30), D(2026, 10, 25, 2, 30))]
        for local, utc in cases:
            self.assertEqual(b.to_utc(local), utc, str(local))

    def test_round_trip_every_hour_of_a_year_except_the_repeated_hour(self):
        for name in ("Europe/Berlin", "Europe/London", "America/New_York", "America/Los_Angeles", "Asia/Tokyo", "UTC"):
            zone = z.lookup(name)
            moment = D(2026, 1, 1)
            repeated = 0
            while moment < D(2027, 1, 1):
                back = zone.to_utc(zone.to_local(moment))
                if back != moment:
                    repeated += 1
                    self.assertEqual(moment - back, datetime.timedelta(hours=1), name + " " + str(moment))
                moment += datetime.timedelta(hours=1)
            self.assertLessEqual(repeated, 1, name)

    def test_to_local(self):
        b = z.lookup("Europe/Berlin")
        self.assertEqual(b.to_local(D(2026, 7, 1, 12, 30)), D(2026, 7, 1, 14, 30))
        self.assertEqual(b.to_local(D(2026, 12, 3, 13, 30)), D(2026, 12, 3, 14, 30))


class VTimezoneTests(unittest.TestCase):
    def test_berlin(self):
        lines = z.lookup("Europe/Berlin").vtimezone_lines()
        self.assertEqual(lines[0], "BEGIN:VTIMEZONE")
        self.assertEqual(lines[-1], "END:VTIMEZONE")
        self.assertIn("TZID:Europe/Berlin", lines)
        self.assertIn("RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU", lines)
        self.assertIn("RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU", lines)
        self.assertEqual([l for l in lines if l.startswith("TZOFFSET")], ["TZOFFSETFROM:+0100", "TZOFFSETTO:+0200", "TZOFFSETFROM:+0200", "TZOFFSETTO:+0100"])
        self.assertIn("DTSTART:19700329T020000", lines)
        self.assertIn("DTSTART:19701025T030000", lines)

    def test_other_rules_and_fixed_zones(self):
        ny = z.lookup("America/New_York").vtimezone_lines()
        self.assertIn("RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU", ny)
        self.assertIn("RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU", ny)
        self.assertIn("TZOFFSETTO:-0400", ny)
        lon = z.lookup("Europe/London").vtimezone_lines()
        self.assertIn("DTSTART:19700329T010000", lon)
        self.assertIn("DTSTART:19701025T020000", lon)
        tokyo = z.lookup("Asia/Tokyo").vtimezone_lines()
        self.assertEqual([l for l in tokyo if l.startswith("TZOFFSET")], ["TZOFFSETFROM:+0900", "TZOFFSETTO:+0900"])
        self.assertFalse([l for l in tokyo if l.startswith("RRULE") or l.startswith("BEGIN:DAYLIGHT")])
        for zone in ("UTC", "Asia/Kolkata"):
            self.assertIn("TZOFFSETTO:" + ("+0000" if zone == "UTC" else "+0530"), z.lookup(zone).vtimezone_lines())


if __name__ == "__main__":
    unittest.main()

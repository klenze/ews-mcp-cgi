#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Berlin time rules and ISO parsing, including the exact instants of the summer-time changeovers.

    python3 tests/test_timeutil.py
"""
import datetime
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib"))

from ewsmcp import timeutil as t  # noqa: E402

D = datetime.datetime


class OffsetTests(unittest.TestCase):
    def test_last_sundays(self):
        self.assertEqual((t._last_sunday(2026, 3), t._last_sunday(2026, 10)), (datetime.date(2026, 3, 29), datetime.date(2026, 10, 25)))
        self.assertEqual((t._last_sunday(2027, 3), t._last_sunday(2027, 10)), (datetime.date(2027, 3, 28), datetime.date(2027, 10, 31)))
        self.assertEqual(t._last_sunday(2026, 12), datetime.date(2026, 12, 27))

    def test_the_changeover_instants_are_exact(self):
        self.assertEqual(t.berlin_offset_hours(D(2026, 3, 29, 0, 59, 59)), 1)
        self.assertEqual(t.berlin_offset_hours(D(2026, 3, 29, 1, 0, 0)), 2, "summer time starts at 01:00 UTC")
        self.assertEqual(t.berlin_offset_hours(D(2026, 10, 25, 0, 59, 59)), 2)
        self.assertEqual(t.berlin_offset_hours(D(2026, 10, 25, 1, 0, 0)), 1, "and ends at 01:00 UTC")
        self.assertEqual((t.berlin_offset_hours(D(2026, 1, 15)), t.berlin_offset_hours(D(2026, 7, 15))), (1, 2))

    def test_utc_to_berlin_text(self):
        self.assertEqual(t.to_berlin("2026-03-29T00:59:59Z"), "2026-03-29 01:59")
        self.assertEqual(t.to_berlin("2026-03-29T01:00:00Z"), "2026-03-29 03:00")
        self.assertEqual(t.to_berlin("2026-10-25T00:59:00Z"), "2026-10-25 02:59")
        self.assertEqual(t.to_berlin("2026-10-25T01:00:00Z"), "2026-10-25 02:00")
        self.assertEqual((t.to_berlin(""), t.to_berlin(None), t.to_berlin("garbage")), ("", "", ""))


class ConversionTests(unittest.TestCase):
    def test_local_to_utc(self):
        for local, utc in (("2026-12-03 14:30", "2026-12-03T13:30:00Z"), ("2026-07-01 14:30", "2026-07-01T12:30:00Z"), ("2026-07-01", "2026-06-30T22:00:00Z"),
                           ("2026-12-03T14:30", "2026-12-03T13:30:00Z"), ("2026-03-29 03:30", "2026-03-29T01:30:00Z"), ("2026-03-29 01:30", "2026-03-29T00:30:00Z"),
                           ("2026-10-25 03:30", "2026-10-25T02:30:00Z"), ("2026-10-25 01:30", "2026-10-24T23:30:00Z")):
            self.assertEqual(t.iso_z(t.berlin_to_utc(local)), utc, local)

    def test_a_text_with_its_own_zone_is_taken_as_that_zone(self):
        self.assertEqual(t.iso_z(t.berlin_to_utc("2026-12-03T10:00:00+01:00")), "2026-12-03T09:00:00Z")
        self.assertEqual(t.iso_z(t.berlin_to_utc("2026-12-03T10:00:00Z")), "2026-12-03T10:00:00Z")
        self.assertEqual(t.iso_z(t.parse_utc("2026-12-03T10:00:00-05:30")), "2026-12-03T15:30:00Z")
        self.assertEqual(t.iso_z(t.parse_utc("2026-12-03T10:00:00.123Z")), "2026-12-03T10:00:00Z")

    def test_round_trip_in_both_seasons(self):
        for local in ("2026-01-15 08:00", "2026-07-15 08:00", "2026-12-31 23:59"):
            self.assertEqual(t.to_berlin(t.iso_z(t.berlin_to_utc(local))), local)

    def test_bad_input_is_a_value_error_that_helps(self):
        for bad in ("", "tomorrow", "2026-13-01", "2026-02-30", "12.03.2026", None, "2026-12-03 25:00"):
            with self.assertRaises(ValueError):
                t.berlin_to_utc(bad)
        with self.assertRaises(ValueError) as cm:
            t.berlin_to_utc("soon")
        self.assertIn("2026-12-03 14:30", str(cm.exception))

    def test_today_is_a_date(self):
        self.assertIsInstance(t.today_berlin(), datetime.date)


if __name__ == "__main__":
    unittest.main()

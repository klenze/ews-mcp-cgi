# SPDX-License-Identifier: GPL-2.0-or-later
"""The "caldav" request profile of ews.check_request, the XML the calendar write builders produce, and the CGI entry point's refusals."""
import datetime
import os
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lib"))
from ewsmcp import calconv, ews  # noqa: E402


def env(op):
    return ews.envelope(op, "Exchange2010_SP2")


def event(text_body="DTSTART;TZID=Europe/Berlin:20300610T090000\r\nDTEND;TZID=Europe/Berlin:20300610T100000\r\nSUMMARY:A & B <c>\r\n"):
    return calconv.parse_event("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:u1\r\n" + text_body + "END:VEVENT\r\nEND:VCALENDAR\r\n")


UPDATE = ('<m:UpdateItem ConflictResolution="NeverOverwrite" SendMeetingInvitationsOrCancellations="SendToNone"><m:ItemChanges><t:ItemChange><t:ItemId Id="x" ChangeKey="y"/>'
          '<t:Updates>{0}</t:Updates></t:ItemChange></m:ItemChanges></m:UpdateItem>')
SUBJECT = '<t:SetItemField><t:FieldURI FieldURI="item:Subject"/><t:CalendarItem><t:Subject>s</t:Subject></t:CalendarItem></t:SetItemField>'
DELETE = '<m:DeleteItem DeleteType="{0}" SendMeetingCancellations="{1}"><m:ItemIds><t:ItemId Id="x"/></m:ItemIds></m:DeleteItem>'


class ProfileTests(unittest.TestCase):
    def refused(self, op, profile="caldav"):
        with self.assertRaises(ews.Refused):
            ews.check_request(env(op), profile)

    def test_mcp_profile_cannot_change_or_delete_or_sync(self):
        self.refused(UPDATE.format(SUBJECT), "mcp")
        self.refused(DELETE.format("MoveToDeletedItems", "SendToNone"), "mcp")
        self.refused('<m:SyncFolderItems><m:SyncFolderId><t:DistinguishedFolderId Id="calendar"/></m:SyncFolderId></m:SyncFolderItems>', "mcp")

    def test_caldav_profile_allows_the_calendar_operations(self):
        self.assertEqual(ews.check_request(env(UPDATE.format(SUBJECT)), "caldav"), "UpdateItem")
        self.assertEqual(ews.check_request(env(DELETE.format("MoveToDeletedItems", "SendToNone")), "caldav"), "DeleteItem")
        self.assertEqual(ews.check_request(env('<m:SyncFolderItems/>'), "caldav"), "SyncFolderItems")

    def test_updates_must_not_notify_or_touch_other_fields(self):
        self.refused(UPDATE.format(SUBJECT).replace("SendToNone", "SendToAllAndSaveCopy"))
        self.refused(UPDATE.format(SUBJECT).replace(' SendMeetingInvitationsOrCancellations="SendToNone"', ""))
        self.refused(UPDATE.format(SUBJECT.replace("item:Subject", "message:IsRead")))
        self.refused(UPDATE.format(SUBJECT.replace("item:Subject", "item:Attachments")))
        self.refused(UPDATE.format("").replace("<t:Updates></t:Updates>", "<t:Updates/>"))
        self.refused(UPDATE.format('<t:AppendToItemField><t:FieldURI FieldURI="item:Body"/><t:CalendarItem/></t:AppendToItemField>'))
        self.refused(UPDATE.format(SUBJECT).replace('ConflictResolution="NeverOverwrite"', 'MessageDisposition="SendAndSaveCopy"'))

    def test_deletes_are_recoverable_and_silent(self):
        self.refused(DELETE.format("HardDelete", "SendToNone"))
        self.refused(DELETE.format("SoftDelete", "SendToNone"))
        self.refused(DELETE.format("MoveToDeletedItems", "SendToAllAndSaveCopy"))
        self.refused('<m:DeleteItem DeleteType="MoveToDeletedItems"><m:ItemIds/></m:DeleteItem>')

    def test_caldav_profile_creates_only_calendar_items(self):
        msg = '<m:CreateItem MessageDisposition="SaveOnly"><m:Items><t:Message><t:Subject>x</t:Subject></t:Message></m:Items></m:CreateItem>'
        self.refused(msg)
        self.assertEqual(ews.check_request(env(msg), "mcp"), "CreateItem")
        cal = '<m:CreateItem SendMeetingInvitations="{0}"><m:Items><t:CalendarItem/></m:Items></m:CreateItem>'
        self.refused(cal.format("SendToAllAndSaveCopy"))
        self.assertEqual(ews.check_request(env(cal.format("SendToNone")), "caldav"), "CreateItem")

    def test_unknown_profile_and_other_operations(self):
        self.refused("<m:SendItem/>")
        self.refused("<m:MoveItem/>")
        self.refused("<m:CreateItem/>", "nonsense")


class BuilderTests(unittest.TestCase):
    def wrapped(self, inner):
        return ET.fromstring(env("<m:CreateItem SendMeetingInvitations=\"SendToNone\"><m:Items>{0}</m:Items></m:CreateItem>".format(inner)))

    def test_new_item_is_well_formed_escaped_and_in_schema_order(self):
        ev = event("DTSTART;TZID=Europe/Berlin:20300610T090000\r\nDTEND;TZID=Europe/Berlin:20300610T100000\r\nSUMMARY:A & B <c>\r\nLOCATION:Room\r\nRRULE:FREQ=WEEKLY;COUNT=2\r\n"
                   "ATTENDEE;CN=Z:mailto:z@x.org\r\nBEGIN:VALARM\r\nACTION:DISPLAY\r\nTRIGGER:-PT5M\r\nEND:VALARM\r\n")
        root = self.wrapped(ews.calendar_item_xml(ev))
        item = root.find(".//{%s}CalendarItem" % ews.NS_T)
        names = [c.tag.split("}")[1] for c in item]
        self.assertEqual(names, ["Subject", "Sensitivity", "Body", "ReminderIsSet", "ReminderMinutesBeforeStart", "UID", "Start", "End", "IsAllDayEvent", "LegacyFreeBusyStatus",
                                 "Location", "RequiredAttendees", "Recurrence", "StartTimeZone", "EndTimeZone"])
        self.assertEqual(item.find("{%s}Subject" % ews.NS_T).text, "A & B <c>")
        self.assertEqual(item.find("{%s}Start" % ews.NS_T).text, "2030-06-10T07:00:00Z")

    def test_the_xml_passes_the_caldav_filter(self):
        ev = event()
        ews.check_request(env('<m:CreateItem SendMeetingInvitations="SendToNone"><m:Items>{0}</m:Items></m:CreateItem>'.format(ews.calendar_item_xml(ev))), "caldav")
        sets = "".join(ews.calendar_set_fields(ev))
        ews.check_request(env(UPDATE.format(sets)), "caldav")
        ews.check_request(env(UPDATE.format("".join(ews.calendar_set_fields(ev, with_recurrence=False, with_attendees=False)))), "caldav")

    def test_recurrence_elements(self):
        cases = {"FREQ=DAILY;INTERVAL=2": ["DailyRecurrence", "Interval"], "FREQ=WEEKLY;BYDAY=MO,FR": ["WeeklyRecurrence", "DaysOfWeek"],
                 "FREQ=MONTHLY;BYMONTHDAY=3": ["AbsoluteMonthlyRecurrence", "DayOfMonth"], "FREQ=MONTHLY;BYDAY=2TU": ["RelativeMonthlyRecurrence", "DayOfWeekIndex"],
                 "FREQ=YEARLY;BYMONTH=5;BYMONTHDAY=4": ["AbsoluteYearlyRecurrence", "Month"], "FREQ=YEARLY;BYMONTH=11;BYDAY=4TH": ["RelativeYearlyRecurrence", "DayOfWeekIndex"]}
        for rule, expect in cases.items():
            ev = event("DTSTART:20300610T090000Z\r\nDTEND:20300610T100000Z\r\nRRULE:{0}\r\n".format(rule.replace("4TH", "4TH")))
            xml = ews.recurrence_xml(ev.recurrence)
            for e in expect:
                self.assertIn(e, xml, rule)
            self.assertIn("NoEndRecurrence", xml)
            ET.fromstring("<r xmlns:t='x'>" + xml + "</r>")

    def test_all_day_and_utc_zone(self):
        ev = calconv.parse_event("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:u\r\nDTSTART;VALUE=DATE:20300611\r\nDTEND;VALUE=DATE:20300612\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
        xml = ews.calendar_item_xml(ev)
        self.assertIn("<t:IsAllDayEvent>true</t:IsAllDayEvent>", xml)
        self.assertIn("2030-06-10T22:00:00Z", xml)
        ev = calconv.parse_event("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:u\r\nDTSTART:20300611T080000Z\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
        self.assertIn('<t:StartTimeZone Id="UTC"/>', ews.calendar_item_xml(ev))


class ProxyConfigTests(unittest.TestCase):
    def load(self, extra):
        import json
        import tempfile
        cfg = {"url": "https://x.example.org/EWS/Exchange.asmx", "username": "u", "password": "p"}
        cfg.update(extra)
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(cfg, f)
        self.addCleanup(os.unlink, f.name)
        saved = os.environ.pop("EWS_PROXY", None)
        try:
            return ews.load_config(f.name)
        finally:
            if saved is not None:
                os.environ["EWS_PROXY"] = saved

    def test_proxy_and_alias(self):
        self.assertEqual(self.load({"proxy": "http://p:3128"})["proxy"], "http://p:3128")
        self.assertEqual(self.load({"http_proxy": "http://q:3128"})["proxy"], "http://q:3128")
        self.assertEqual(self.load({"proxy": "http://p:3128", "http_proxy": "http://q:1"})["proxy"], "http://p:3128")
        self.assertNotIn("proxy", self.load({}))


class CgiTests(unittest.TestCase):
    def run_cgi(self, **env_vars):
        base = {"PATH": os.environ.get("PATH", "")}
        base.update(env_vars)
        return subprocess.run([sys.executable, os.path.join(ROOT, "caldav", "dav.py")], env=base, input=b"x" * 50, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30, cwd=ROOT)

    def test_not_cgi(self):
        p = self.run_cgi()
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(p.stdout, b"")

    def test_without_login_it_answers_403_and_reads_the_body(self):
        p = self.run_cgi(GATEWAY_INTERFACE="CGI/1.1", REQUEST_METHOD="PUT", CONTENT_LENGTH="50", PATH_INFO="/calendars/me/calendar/a.ics")
        self.assertTrue(p.stdout.startswith(b"Status: 403 Forbidden\r\n"), p.stdout[:80])
        self.assertEqual(p.stderr, b"")

    def test_oversized_body_is_refused_without_exchange(self):
        p = self.run_cgi(GATEWAY_INTERFACE="CGI/1.1", REQUEST_METHOD="PUT", REMOTE_USER="u", CONTENT_LENGTH=str(50 * 1024 * 1024))
        self.assertTrue(p.stdout.startswith(b"Status: 413"), p.stdout[:80])


if __name__ == "__main__":
    unittest.main()

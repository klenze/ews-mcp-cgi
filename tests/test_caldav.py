# SPDX-License-Identifier: GPL-2.0-or-later
"""Tests for the CalDAV protocol layer (ewsmcp.caldav) over a fake calendar."""
import os
import shutil
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "lib"))
sys.path.insert(0, HERE)
from ewsmcp import caldav, calindex, ews, tzdata  # noqa: E402
from fake_calendar import FakeCalendar  # noqa: E402

NS = {"d": "DAV:", "c": "urn:ietf:params:xml:ns:caldav", "cs": "http://calendarserver.org/ns/"}
BASE = "/dav.py"
CALPATH = BASE + caldav.CAL


def ics(uid, body, extra=""):
    return ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//t//EN\r\n" + extra + "BEGIN:VEVENT\r\nUID:" + uid + "\r\nDTSTAMP:20260101T000000Z\r\n" + body + "END:VEVENT\r\nEND:VCALENDAR\r\n").encode()


SIMPLE = "DTSTART:20300610T080000Z\r\nDTEND:20300610T090000Z\r\nSUMMARY:Hello\r\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.cal = FakeCalendar()
        self.server = self.make_server()

    def make_server(self):
        return caldav.Server(self.cal, calindex.Index(self.cal, self.tmp, "tester"), BASE, tzdata.DEFAULT, os.path.join(self.tmp, "write.lock"))

    def do(self, method, path, body=b"", **headers):
        if isinstance(body, str):
            body = body.encode()
        return caldav.handle(caldav.Request(method, path, headers, body), self.server)

    def xml(self, resp):
        self.assertEqual(resp.status, 207, resp.body[:300])
        return ET.fromstring(resp.body)

    def hrefs(self, root):
        return [h.text for h in root.findall("d:response/d:href", NS)]

    def header(self, resp, name):
        return next((v for k, v in resp.headers if k.lower() == name.lower()), None)


class DiscoveryTests(Base):
    def test_options(self):
        r = self.do("OPTIONS", "/")
        self.assertEqual(r.status, 200)
        self.assertIn("calendar-access", self.header(r, "DAV"))

    def test_discovery_chain(self):
        root = self.xml(self.do("PROPFIND", "/", '<d:propfind xmlns:d="DAV:"><d:prop><d:current-user-principal/></d:prop></d:propfind>', Depth="0"))
        self.assertEqual(root.find(".//d:current-user-principal/d:href", NS).text, BASE + "/principals/me/")
        root = self.xml(self.do("PROPFIND", "/principals/me/", '<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop><c:calendar-home-set/></d:prop></d:propfind>', Depth="0"))
        self.assertEqual(root.find(".//c:calendar-home-set/d:href", NS).text, BASE + "/calendars/me/")
        root = self.xml(self.do("PROPFIND", "/calendars/me/", "", Depth="1"))
        self.assertIn(CALPATH, self.hrefs(root))

    def test_calendar_properties_and_unknown_property(self):
        body = ('<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" xmlns:cs="http://calendarserver.org/ns/" xmlns:x="urn:x"><d:prop><d:resourcetype/><cs:getctag/>'
                '<c:supported-calendar-component-set/><x:weird/></d:prop></d:propfind>')
        root = self.xml(self.do("PROPFIND", caldav.CAL, body, Depth="0"))
        self.assertIsNotNone(root.find(".//d:resourcetype/c:calendar", NS))
        self.assertTrue(root.find(".//cs:getctag", NS).text)
        self.assertEqual(root.find(".//c:comp", NS).get("name"), "VEVENT")
        stats = root.findall(".//d:propstat", NS)
        self.assertEqual([s.find("d:status", NS).text for s in stats], ["HTTP/1.1 200 OK", "HTTP/1.1 404 Not Found"])

    def test_unknown_paths(self):
        self.assertEqual(self.do("PROPFIND", "/calendars/other/").status, 404)
        self.assertEqual(self.do("MKCALENDAR", caldav.CAL).status, 403)
        self.assertEqual(self.do("PROPPATCH", caldav.CAL).status, 403)
        self.assertEqual(self.do("PROPFIND", "/calendars/me", "", Depth="0").status, 301)

    def test_doctype_rejected(self):
        r = self.do("PROPFIND", "/", '<!DOCTYPE x [<!ENTITY a "b">]><d:propfind xmlns:d="DAV:"/>')
        self.assertEqual(r.status, 400)


class ReadTests(Base):
    def setUp(self):
        Base.setUp(self)
        self.cal.add(uid="one@x", subject="One", start="2030-03-01T09:00:00Z", end="2030-03-01T10:00:00Z")
        self.cal.add(uid="two@x", subject="Two, with comma", start="2031-03-01T09:00:00Z", end="2031-03-01T10:00:00Z")
        series = self.cal.add(uid="series@x", subject="Weekly", type="RecurringMaster", is_recurring=True, start="2030-06-12T07:00:00Z", end="2030-06-12T08:00:00Z",
                              recurrence={"pattern": "Weekly", "interval": 1, "days": ["Wednesday"], "first_day": "Monday", "range": {"type": "Numbered", "start": "2030-06-12", "count": 5}},
                              last_occurrence_end="2030-07-10T08:00:00Z")
        self.series = series

    def test_listing_with_etags(self):
        root = self.xml(self.do("PROPFIND", caldav.CAL, '<d:propfind xmlns:d="DAV:"><d:prop><d:getetag/></d:prop></d:propfind>', Depth="1"))
        self.assertEqual(self.hrefs(root), [CALPATH, CALPATH + "one@x.ics", CALPATH + "series@x.ics", CALPATH + "two@x.ics"])
        tags = [e.text for e in root.findall(".//d:getetag", NS)]
        self.assertTrue(all(t.startswith('"CK') for t in tags[1:] if t))

    def test_query_all_with_data_and_time_range(self):
        q = ('<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop><d:getetag/><c:calendar-data/></d:prop>'
             '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">{0}</c:comp-filter></c:comp-filter></c:filter></c:calendar-query>')
        root = self.xml(self.do("REPORT", caldav.CAL, q.format(""), Depth="1"))
        self.assertEqual(len(root.findall("d:response", NS)), 3)
        data = [e.text for e in root.findall(".//c:calendar-data", NS)]
        self.assertTrue(all("BEGIN:VCALENDAR" in t and "BEGIN:VEVENT" in t for t in data))
        self.assertTrue(any("RRULE:FREQ=WEEKLY" in t for t in data))
        rng = '<c:time-range start="20300601T000000Z" end="20300701T000000Z"/>'
        root = self.xml(self.do("REPORT", caldav.CAL, q.format(rng)))
        self.assertEqual(self.hrefs(root), [CALPATH + "series@x.ics"])
        rng = '<c:time-range start="20310101T000000Z" end="20320101T000000Z"/>'
        self.assertEqual(self.hrefs(self.xml(self.do("REPORT", caldav.CAL, q.format(rng)))), [CALPATH + "two@x.ics"])

    def test_multiget_with_missing(self):
        body = ('<c:calendar-multiget xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav"><d:prop><d:getetag/><c:calendar-data/></d:prop><d:href>{0}one@x.ics</d:href><d:href>{0}nope.ics</d:href></c:calendar-multiget>').format(CALPATH)
        root = self.xml(self.do("REPORT", caldav.CAL, body))
        rs = root.findall("d:response", NS)
        self.assertEqual(len(rs), 2)
        self.assertIn("404", rs[1].find("d:status", NS).text)
        self.assertIn("SUMMARY:One", rs[0].find(".//c:calendar-data", NS).text)

    def test_sync_collection_refused_cleanly(self):
        r = self.do("REPORT", caldav.CAL, '<d:sync-collection xmlns:d="DAV:"><d:sync-token/><d:prop><d:getetag/></d:prop></d:sync-collection>')
        self.assertEqual(r.status, 403)
        self.assertIn(b"supported-report", r.body)

    def test_get_and_head(self):
        r = self.do("GET", caldav.CAL + "two@x.ics")
        self.assertEqual(r.status, 200)
        self.assertIn(b"SUMMARY:Two\\, with comma", r.body)
        self.assertTrue(self.header(r, "ETag").startswith('"CK'))
        h = self.do("HEAD", caldav.CAL + "two@x.ics")
        self.assertEqual((h.status, h.body), (200, b""))
        self.assertEqual(self.do("GET", caldav.CAL + "none.ics").status, 404)

    def test_text_is_cached_by_change_key(self):
        self.do("GET", caldav.CAL + "one@x.ics")
        before = list(self.cal.calls)
        self.do("GET", caldav.CAL + "one@x.ics")
        new = self.cal.calls[len(before):]
        self.assertEqual([c for c in new if c.startswith("get")], [])

    def test_changes_arrive_by_sync(self):
        self.do("PROPFIND", caldav.CAL, "", Depth="1")
        ctag1 = self.server.index.ctag()
        self.cal.add(uid="three@x", subject="Three")
        root = self.xml(self.do("PROPFIND", caldav.CAL, "", Depth="1"))
        self.assertIn(CALPATH + "three@x.ics", self.hrefs(root))
        self.assertNotEqual(self.server.index.ctag(), ctag1)
        gone = [k for k, v in self.cal.items.items() if v["uid"] == "one@x"][0]
        self.cal.delete_calendar_item(gone)
        self.assertNotIn(CALPATH + "one@x.ics", self.hrefs(self.xml(self.do("PROPFIND", caldav.CAL, "", Depth="1"))))

    def test_bad_sync_state_rebuilds(self):
        self.do("PROPFIND", caldav.CAL, "", Depth="1")
        real = self.cal.sync_calendar
        calls = []

        def flaky(state=None):
            calls.append(state)
            if state:
                raise ews.EwsError("bad state", "ErrorInvalidSyncStateData")
            return real(None)
        self.cal.sync_calendar = flaky
        self.assertEqual(len(self.hrefs(self.xml(self.do("PROPFIND", caldav.CAL, "", Depth="1")))), 4)
        self.assertEqual(calls[-1], None)

    def test_duplicate_uid_gets_distinct_names_and_uids(self):
        self.cal.add(uid="one@x", subject="Twin")
        root = self.xml(self.do("PROPFIND", caldav.CAL, "", Depth="1"))
        names = [h for h in self.hrefs(root) if "one@x" in h]
        self.assertEqual(len(names), 2)
        uids = set()
        for n in names:
            body = self.do("GET", n[len(BASE):]).body.decode()
            uids.add([l for l in body.splitlines() if l.startswith("UID:")][0])
        self.assertEqual(len(uids), 2)

    def test_exchange_failures_map_to_502(self):
        self.cal.fail = ews.AuthError("bad password")
        self.assertEqual(self.do("PROPFIND", caldav.CAL, "", Depth="1").status, 502)
        self.cal.fail = ews.Unreachable("down")
        self.assertEqual(self.do("GET", caldav.CAL + "one@x.ics").status, 502)


class WriteTests(Base):
    def test_create_update_delete(self):
        r = self.do("PUT", caldav.CAL + "new@phone.ics", ics("new@phone", SIMPLE), **{"If-None-Match": "*"})
        self.assertEqual(r.status, 201, r.body)
        tag = self.header(r, "ETag")
        self.assertTrue(tag)
        item = [v for v in self.cal.items.values() if v["uid"] == "new@phone"][0]
        self.assertEqual((item["subject"], item["start"], item["end"]), ("Hello", "2030-06-10T08:00:00Z", "2030-06-10T09:00:00Z"))
        self.assertEqual(self.do("PUT", caldav.CAL + "new@phone.ics", ics("new@phone", SIMPLE), **{"If-None-Match": "*"}).status, 412)
        edited = SIMPLE.replace("Hello", "Edited").replace("080000Z", "100000Z").replace("090000Z", "110000Z")
        r = self.do("PUT", caldav.CAL + "new@phone.ics", ics("new@phone", edited), **{"If-Match": tag})
        self.assertEqual(r.status, 204)
        item = self.cal.items[item["id"]]
        self.assertEqual((item["subject"], item["start"]), ("Edited", "2030-06-10T10:00:00Z"))
        self.assertEqual(self.do("PUT", caldav.CAL + "new@phone.ics", ics("new@phone", edited), **{"If-Match": tag}).status, 412)   # stale tag
        r = self.do("DELETE", caldav.CAL + "new@phone.ics", **{"If-Match": tag})
        self.assertEqual(r.status, 412)
        tag2 = self.header(self.do("GET", caldav.CAL + "new@phone.ics"), "ETag")
        self.assertEqual(self.do("DELETE", caldav.CAL + "new@phone.ics", **{"If-Match": tag2}).status, 204)
        self.assertEqual(self.do("GET", caldav.CAL + "new@phone.ics").status, 404)
        self.assertEqual(self.do("DELETE", caldav.CAL + "new@phone.ics").status, 404)

    def test_put_without_precondition_overwrites(self):
        self.do("PUT", caldav.CAL + "a@p.ics", ics("a@p", SIMPLE))
        r = self.do("PUT", caldav.CAL + "a@p.ics", ics("a@p", SIMPLE.replace("Hello", "Again")))
        self.assertEqual(r.status, 204)

    def test_uid_conflict_on_other_name(self):
        self.do("PUT", caldav.CAL + "a@p.ics", ics("a@p", SIMPLE))
        r = self.do("PUT", caldav.CAL + "other.ics", ics("a@p", SIMPLE))
        self.assertEqual(r.status, 409)
        self.assertIn(b"no-uid-conflict", r.body)

    def test_unsupported_and_garbage_are_refused_before_exchange(self):
        before = len(self.cal.calls)
        self.assertEqual(self.do("PUT", caldav.CAL + "x.ics", b"nonsense").status, 400)
        self.assertEqual(self.do("PUT", caldav.CAL + "x.ics", ics("x", "DTSTART;TZID=Mars/Base:20300610T080000\r\n")).status, 403)
        self.assertEqual(self.do("PUT", caldav.CAL + "x.ics", b"\xff\xfe").status, 400)
        self.assertEqual(self.cal.calls[before:], [])

    def test_series_with_exception_and_exdate(self):
        body = ("DTSTART;TZID=Europe/Berlin:20300612T090000\r\nDTEND;TZID=Europe/Berlin:20300612T100000\r\nSUMMARY:Weekly\r\nRRULE:FREQ=WEEKLY;COUNT=5;BYDAY=WE\r\n"
                "EXDATE;TZID=Europe/Berlin:20300626T090000\r\n")
        override = ("RECURRENCE-ID;TZID=Europe/Berlin:20300619T090000\r\nDTSTART;TZID=Europe/Berlin:20300619T120000\r\nDTEND;TZID=Europe/Berlin:20300619T130000\r\nSUMMARY:Moved\r\n")
        text = ics("s@p", body).decode().replace("END:VEVENT\r\nEND:VCALENDAR", "END:VEVENT\r\nBEGIN:VEVENT\r\nUID:s@p\r\nDTSTAMP:20260101T000000Z\r\n" + override + "END:VEVENT\r\nEND:VCALENDAR")
        r = self.do("PUT", caldav.CAL + "s@p.ics", text)
        self.assertEqual(r.status, 201, r.body)
        master = [v for v in self.cal.items.values() if v["uid"] == "s@p" and v["type"] == "RecurringMaster"][0]
        self.assertEqual(master["deleted"], ["2030-06-26T07:00:00Z"])
        exc = [v for v in self.cal.items.values() if v["type"] == "Exception"]
        self.assertEqual([(x["subject"], x["start"]) for x in exc], [("Moved", "2030-06-19T10:00:00Z")])
        got = self.do("GET", caldav.CAL + "s@p.ics").body.decode()
        self.assertIn("RRULE:FREQ=WEEKLY;BYDAY=WE;WKST=MO;COUNT=5", got)
        self.assertEqual(got.count("BEGIN:VEVENT"), 2)
        self.assertIn("EXDATE;TZID=Europe/Berlin:20300626T090000", got)
        # writing back what we read changes nothing in Exchange
        calls = len(self.cal.calls)
        tag = self.header(self.do("GET", caldav.CAL + "s@p.ics"), "ETag")
        self.assertEqual(self.do("PUT", caldav.CAL + "s@p.ics", got, **{"If-Match": tag}).status, 204)
        self.assertEqual([c for c in self.cal.calls[calls:] if c in ("create", "delete", "find")], [])
        self.assertEqual(len([v for v in self.cal.items.values() if v["type"] == "Exception"]), 1)

    def test_attendees_of_a_meeting_are_left_alone(self):
        item = self.cal.add(uid="m@x", subject="Meet", is_meeting=True, required=[{"name": "B", "address": "b@x.org", "response": "Accept"}],
                            organizer={"name": "Boss", "address": "boss@x.org"})
        text = self.do("GET", caldav.CAL + "m@x.ics").body.decode().replace("SUMMARY:Meet", "SUMMARY:Meet renamed")
        text = "\r\n".join(l for l in text.split("\r\n") if not l.startswith("ATTENDEE"))
        self.assertEqual(self.do("PUT", caldav.CAL + "m@x.ics", text).status, 204)
        self.assertEqual(self.cal.items[item["id"]]["subject"], "Meet renamed")
        self.assertEqual(len(self.cal.items[item["id"]]["required"]), 1)

    def test_conflict_from_exchange_is_412(self):
        self.do("PUT", caldav.CAL + "a@p.ics", ics("a@p", SIMPLE))
        self.cal.fail = None
        orig = self.cal.update_calendar_item

        def stale(*a, **k):
            raise ews.EwsError("conflict", "ErrorIrresolvableConflict")
        self.cal.update_calendar_item = stale
        self.assertEqual(self.do("PUT", caldav.CAL + "a@p.ics", ics("a@p", SIMPLE)).status, 412)
        self.cal.update_calendar_item = orig


if __name__ == "__main__":
    unittest.main()

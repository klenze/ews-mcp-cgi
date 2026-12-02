#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The EWS client against a fake Exchange (NTLM-checked, 127.0.0.1): login, request filter, operations, failures.

    python3 tests/test_ews.py
"""
import json
import logging
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lib"))
sys.path.insert(0, HERE)

from fake_exchange import FakeExchange  # noqa: E402
from ewsmcp import ews  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.fx = FakeExchange()
        self.addCleanup(self.fx.stop)
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.clients = []

    def tearDown(self):
        for c in self.clients:
            c.close()

    def client(self, **extra):
        path = os.path.join(self.tmp, "ews_credentials")
        with open(path, "w") as f:
            json.dump(self.fx.config(**extra), f)
        c = ews.Ews(ews.load_config(path))
        self.clients.append(c)
        return c

    def ops(self):
        return [op for op, _ in self.fx.state.requests]


ENVELOPE = ews.envelope


def op(xml):
    return ENVELOPE(xml, ews.DEFAULT_VERSION)


class ConfigTests(Base):
    def write(self, data):
        path = os.path.join(self.tmp, "c")
        with open(path, "w") as f:
            f.write(data if isinstance(data, str) else json.dumps(data))
        return path

    def test_a_good_file(self):
        cfg = ews.load_config(self.write({"url": "https://email.example.org/EWS/Exchange.asmx", "username": "me", "password": "pw", "domain": "", "foo": 1}))
        self.assertEqual((cfg["username"], cfg["version"]), ("me", ews.DEFAULT_VERSION))
        self.assertNotIn("foo", cfg)

    def test_the_environment_can_set_a_proxy_for_this_run(self):
        good = {"url": "https://h/EWS/Exchange.asmx", "username": "me", "password": "pw", "proxy": "http://from-file:3128"}
        path = self.write(good)
        self.assertEqual(ews.load_config(path)["proxy"], "http://from-file:3128")
        os.environ["EWS_PROXY"] = "http://from-env:3128"
        self.addCleanup(os.environ.pop, "EWS_PROXY", None)
        self.assertEqual(ews.load_config(path)["proxy"], "http://from-env:3128")

    def test_problems_are_named(self):
        good = {"url": "https://h/EWS/Exchange.asmx", "username": "me", "password": "pw"}
        cases = [(None, "not configured"), ("{oops", "not valid JSON"), ("[]", "JSON object"), (dict(good, password="YOUR-PASSWORD"), "password"),
                 (dict(good, url="ftp://h/x"), "url"), (dict(good, username="a:b"), "colon"), (dict(good, version="Exchange1999"), "version"),
                 ({k: v for k, v in good.items() if k != "username"}, "username")]
        for data, word in cases:
            path = os.path.join(self.tmp, "none") if data is None else self.write(data)
            with self.assertRaises(ews.ConfigError) as cm:
                ews.load_config(path)
            self.assertIn(word, str(cm.exception))


class FilterTests(unittest.TestCase):
    def test_the_harmless_operations_pass(self):
        for xml in ('<m:GetFolder/>', '<m:FindFolder/>', '<m:FindItem/>', '<m:GetItem/>'):
            self.assertEqual(ews.check_request(op(xml)), xml[3:-2])

    def test_everything_that_could_send_change_or_delete_is_refused(self):
        for name in ("SendItem", "DeleteItem", "MoveItem", "CopyItem", "UpdateItem", "EmptyFolder", "DeleteFolder", "MarkAllItemsAsRead", "CreateFolder",
                     "UpdateFolder", "MoveFolder", "CreateAttachment", "CreateManagedFolder", "ExpandDL", "ResolveNames", "Subscribe", "UpdateInboxRules", "ApplyConversationAction"):
            with self.assertRaises(ews.Refused, msg=name):
                ews.check_request(op("<m:{0}/>".format(name)))

    def test_create_item_may_only_save_or_create_without_invitations(self):
        ok = [
            '<m:CreateItem MessageDisposition="SaveOnly"><m:Items><t:Message/></m:Items></m:CreateItem>',
            '<m:CreateItem MessageDisposition="SaveOnly"><m:Items><t:ReplyToItem/></m:Items></m:CreateItem>',
            '<m:CreateItem MessageDisposition="SaveOnly"><m:Items><t:ReplyAllToItem/></m:Items></m:CreateItem>',
            '<m:CreateItem SendMeetingInvitations="SendToNone"><m:Items><t:CalendarItem/></m:Items></m:CreateItem>',
        ]
        for xml in ok:
            self.assertEqual(ews.check_request(op(xml)), "CreateItem")
        bad = [
            '<m:CreateItem MessageDisposition="SendOnly"><m:Items><t:Message/></m:Items></m:CreateItem>',
            '<m:CreateItem MessageDisposition="SendAndSaveCopy"><m:Items><t:Message/></m:Items></m:CreateItem>',
            '<m:CreateItem><m:Items><t:Message/></m:Items></m:CreateItem>',
            '<m:CreateItem MessageDisposition="SaveOnly"><m:Items><t:ForwardItem/></m:Items></m:CreateItem>'.replace("SaveOnly", "SendOnly"),
            '<m:CreateItem MessageDisposition="SaveOnly"><m:Items><t:Message/><t:ReplyToItem/></m:Items></m:CreateItem>'.replace("SaveOnly", "SendOnly"),
            '<m:CreateItem SendMeetingInvitations="SendOnlyToAll"><m:Items><t:CalendarItem/></m:Items></m:CreateItem>',
            '<m:CreateItem SendMeetingInvitations="SendToAllAndSaveCopy"><m:Items><t:CalendarItem/></m:Items></m:CreateItem>',
            '<m:CreateItem><m:Items><t:CalendarItem/></m:Items></m:CreateItem>',
            '<m:CreateItem MessageDisposition="SaveOnly"><m:Items><t:Contact/></m:Items></m:CreateItem>',
            '<m:CreateItem MessageDisposition="SaveOnly"><m:Items><t:Task/></m:Items></m:CreateItem>',
            '<m:CreateItem MessageDisposition="SaveOnly"/>',
            '<m:CreateItem MessageDisposition="SaveOnly" SendMeetingInvitations="SendToAllAndSaveCopy"><m:Items><t:Message/></m:Items></m:CreateItem>',
            '<m:CreateItem MessageDisposition="SendOnly" SendMeetingInvitations="SendToNone"><m:Items><t:CalendarItem/></m:Items></m:CreateItem>',
        ]
        for xml in bad:
            with self.assertRaises(ews.Refused, msg=xml):
                ews.check_request(op(xml))

    def test_a_message_and_a_calendar_item_in_one_request_must_both_be_safe(self):
        mixed = '<m:CreateItem MessageDisposition="SaveOnly" SendMeetingInvitations="SendToNone"><m:Items><t:Message/><t:CalendarItem/></m:Items></m:CreateItem>'
        self.assertEqual(ews.check_request(op(mixed)), "CreateItem")
        with self.assertRaises(ews.Refused):
            ews.check_request(op(mixed.replace("SendToNone", "SendOnlyToAll")))

    def test_malformed_or_multiple_operations_are_refused(self):
        for bad in ("not xml", op("<m:GetFolder/><m:SendItem/>"), op(""), op("<m:GetFolder/>").replace("soap:Body", "soap:Bodyx")):
            with self.assertRaises(ews.Refused):
                ews.check_request(bad)

    def test_the_client_methods_cannot_produce_a_forbidden_request(self):
        class Spy(object):
            sent = []

            def post(self, body, idempotent=True):
                Spy.sent.append(body)
                raise ews.Unreachable("spy")
        client = ews.Ews({"url": "http://x/", "username": "u", "password": "p", "version": ews.DEFAULT_VERSION}, connection=Spy())
        calls = [lambda: client.get_folder("inbox"), client.find_folders, lambda: client.find_items(), lambda: client.get_item("x"),
                 lambda: client.create_draft("s", "b", to=["a@b.c"]), lambda: client.create_reply_draft("i", "k", "b", reply_all=True),
                 lambda: client.calendar_view("2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z"), lambda: client.create_event("s", "2026-01-01T09:00:00Z", "2026-01-01T10:00:00Z", attendees=["a@b.c"])]
        for call in calls:
            with self.assertRaises(ews.Unreachable):
                call()
        self.assertEqual(len(Spy.sent), len(calls))
        for body in Spy.sent:
            text = body.decode("utf-8") if isinstance(body, bytes) else body
            ews.check_request(text)
            for word in ("SendItem", "SendOnly", "SendAndSaveCopy", "SendToAllAndSaveCopy", "DeleteItem", "UpdateItem", "MoveItem"):
                self.assertNotIn(word, text)


class LoginTests(Base):
    def test_ntlm_login_once_per_connection_and_basic_is_never_used(self):
        c = self.client()
        c.get_folder("inbox")
        c.find_items()
        c.get_item("MSG1")
        self.assertEqual(self.fx.state.auth_log, ["type1", "type3 ok"])
        self.assertEqual((self.fx.state.handshakes, self.fx.state.connections), (1, 1))
        self.assertNotIn("basic refused", self.fx.state.auth_log)

    def test_a_wrong_password_is_an_auth_error_and_nothing_else_is_sent(self):
        c = self.client(password="wrong-Passw0rd")
        with self.assertRaises(ews.AuthError) as cm:
            c.get_folder("inbox")
        self.assertIn("refused the login", str(cm.exception))
        self.assertIn("tester", str(cm.exception))
        self.assertNotIn("wrong-Passw0rd", str(cm.exception))
        self.assertEqual(self.fx.state.requests, [])
        self.assertEqual(self.fx.state.auth_log[-1], "type3 BAD")

    def test_the_user_name_is_not_case_sensitive_like_exchange(self):
        c = self.client(username="TESTER")
        self.assertEqual(c.get_folder("inbox")["name"], "Inbox")

    def test_a_server_that_offers_only_basic_is_reported_as_such(self):
        self.fx.state.offer_ntlm = False
        c = self.client()
        with self.assertRaises(ews.AuthError) as cm:
            c.get_folder("inbox")
        self.assertIn("does not offer NTLM", str(cm.exception))
        self.assertIn("Basic", str(cm.exception))
        self.assertEqual(self.fx.state.requests, [])

    def test_a_forgotten_login_is_redone(self):
        c = self.client()
        c.get_folder("inbox")
        self.fx.state.forget_login_once = True
        self.assertEqual(c.get_folder("inbox")["name"], "Inbox")
        self.assertEqual(self.fx.state.handshakes, 2)
        self.assertEqual(self.ops(), ["GetFolder", "GetFolder"])

    def test_a_dropped_connection_is_retried_for_reads(self):
        c = self.client()
        c.get_folder("inbox")
        self.fx.state.drop_next_request = True
        self.assertEqual(c.find_items()["items"][0]["id"], "MSG1")
        self.assertEqual(self.fx.state.connections, 2)

    def test_creating_something_is_never_repeated_after_a_lost_answer(self):
        c = self.client()
        c.get_folder("inbox")
        self.fx.state.drop_response_next = True
        with self.assertRaises(ews.Unreachable) as cm:
            c.create_draft("Hello", "Body", to=["a@example.org"])
        self.assertIn("lost the connection", str(cm.exception))
        self.assertEqual(len(self.fx.state.drafts), 1, "the server did process it once; the client must not have sent it a second time")
        self.assertEqual(self.ops().count("CreateItem"), 1)

    def test_an_unreachable_server(self):
        self.fx.stop()
        c = self.client()
        with self.assertRaises(ews.Unreachable) as cm:
            c.get_folder("inbox")
        self.assertIn("cannot connect", str(cm.exception))

    def test_no_secret_is_logged(self):
        records = []

        class H(logging.Handler):
            def emit(self, record):
                records.append(record.getMessage())
        handler = H()
        logger = logging.getLogger("ewsmcp")
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        c = self.client()
        c.get_folder("inbox")
        c2 = self.client(password="Passw0rd-but-wrong")
        with self.assertRaises(ews.AuthError):
            c2.get_folder("inbox")
        joined = "\n".join(records)
        self.assertNotIn("t3st-Passw0rd", joined)
        self.assertNotIn("Passw0rd", joined)
        self.assertNotIn("t3st", joined)


class ProxyTests(Base):
    def run_proxy(self):
        """A minimal HTTP CONNECT proxy: records the request line and headers, then relays to the requested host."""
        import socket
        import threading
        seen = []
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(5)
        self.addCleanup(server.close)

        def pipe(a, b):
            try:
                while True:
                    data = a.recv(65536)
                    if not data:
                        break
                    b.sendall(data)
            except OSError:
                pass
            finally:
                for x in (a, b):
                    try:
                        x.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

        def serve():
            while True:
                try:
                    client, _ = server.accept()
                except OSError:
                    return
                head = b""
                while b"\r\n\r\n" not in head:
                    chunk = client.recv(4096)
                    if not chunk:
                        break
                    head += chunk
                seen.append(head.decode("latin-1"))
                target = head.split(b" ")[1].decode()
                host, port = target.rsplit(":", 1)
                upstream = socket.create_connection((host, int(port)))
                client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
                threading.Thread(target=pipe, args=(client, upstream), daemon=True).start()
                threading.Thread(target=pipe, args=(upstream, client), daemon=True).start()
        threading.Thread(target=serve, daemon=True).start()
        return server.getsockname()[1], seen

    def test_requests_go_through_an_authenticated_proxy(self):
        import base64 as b64
        port, seen = self.run_proxy()
        # the fake speaks plain HTTP, so the tunnel is only exercised for https URLs: use the connection layer directly
        cfg = self.fx.config(proxy="http://pu%40ser:p%3Aw@127.0.0.1:{0}".format(port))
        cfg.update(version=ews.DEFAULT_VERSION)
        conn = ews.Connection(cfg, timeout=5)
        conn.scheme = "https"          # make the connection layer build a tunnel to the fake (which then answers in plain text)
        with self.assertRaises(ews.Unreachable):
            conn._connect()            # TLS to a plain-HTTP server fails after the tunnel is up: that is enough here
        self.assertTrue(seen, "the proxy was contacted")
        self.assertTrue(seen[0].startswith("CONNECT 127.0.0.1:{0} HTTP/1.".format(self.fx.port)), seen[0][:60])
        expected = "Basic " + b64.b64encode(b"pu@ser:p:w").decode()
        self.assertIn("Proxy-Authorization: " + expected, seen[0])


class ReadTests(Base):
    def test_folders(self):
        c = self.client()
        inbox = c.get_folder("inbox")
        self.assertEqual((inbox["name"], inbox["total"], inbox["unread"]), ("Inbox", 3, 1))
        names = [f["name"] for f in c.find_folders()]
        self.assertEqual(names, ["Inbox", "Drafts", "Sent Items", "Projects"])
        with self.assertRaises(ews.EwsError) as cm:
            c.get_folder("nonexistent")
        self.assertIn("no such folder", str(cm.exception))

    def test_listing_newest_first_with_paging(self):
        c = self.client()
        page = c.find_items(limit=2)
        self.assertEqual([m["id"] for m in page["items"]], ["MSG1", "MSG2"])
        self.assertEqual((page["total"], page["more"]), (3, True))
        page2 = c.find_items(limit=2, offset=2)
        self.assertEqual(([m["id"] for m in page2["items"]], page2["more"]), (["MSG3"], False))
        first = page["items"][0]
        self.assertEqual((first["subject"], first["from"], first["read"], first["hasAttachments"]),
                         ("Quarterly report", {"name": "Alice Example", "address": "alice@example.org"}, False, True))

    def test_filters(self):
        c = self.client()
        self.assertEqual([m["id"] for m in c.find_items(subject_or_body="invoice")["items"]], ["MSG3"])
        self.assertEqual([m["id"] for m in c.find_items(subject_or_body="mensa")["items"]], [])
        self.assertEqual([m["id"] for m in c.find_items(subject_or_body="mensa", in_body=True)["items"]], ["MSG2"])
        self.assertEqual([m["id"] for m in c.find_items(unread_only=True)["items"]], ["MSG1"])
        self.assertEqual([m["id"] for m in c.find_items(since="2026-11-25T00:00:00Z")["items"]], ["MSG1", "MSG2"])
        self.assertEqual([m["id"] for m in c.find_items(until="2026-11-25T00:00:00Z")["items"]], ["MSG3"])
        self.assertEqual([m["id"] for m in c.find_items(subject_or_body="report", unread_only=True, since="2026-11-01T00:00:00Z")["items"]], ["MSG1"])

    def test_search_text_with_xml_special_characters_is_escaped(self):
        c = self.client()
        for needle in ('a<b', 'a&b', 'say "hi"', "it's", "</t:Constant><m:SendItem/>"):
            self.assertEqual(c.find_items(subject_or_body=needle)["items"], [])
        self.assertEqual(set(self.ops()), {"FindItem"})

    def test_limits_are_capped(self):
        c = self.client()
        c.find_items(limit=100000)
        self.assertIn('MaxEntriesReturned="100"', self.fx.state.requests[-1][1])
        c.find_items(limit=0)
        self.assertIn('MaxEntriesReturned="1"', self.fx.state.requests[-1][1])

    def test_reading_a_message(self):
        m = self.client().get_item("MSG1")
        self.assertEqual((m["subject"], m["from"]["address"], m["to"], m["cc"], m["read"]), ("Quarterly report", "alice@example.org", [{"name": "Tester", "address": "tester@example.org"}], [], False))
        self.assertIn("numbers attached", m["body"])
        self.assertEqual(m["bodyType"], "Text")
        self.assertEqual(m["attachments"], [{"name": "report.xlsx", "type": "application/vnd.ms-excel", "size": 20480, "kind": "FileAttachment"}])
        self.assertEqual((m["id"], m["changeKey"]), ("MSG1", "ckMSG1"))
        self.assertTrue(m["messageId"].startswith("<a1@"))
        self.assertFalse(self.fx.state.messages[0]["read"], "reading must not mark the message as read")

    def test_get_item_without_body(self):
        m = self.client().get_item("MSG1", body=False)
        self.assertNotIn("item:Body", self.fx.state.requests[-1][1])

    def test_calendar(self):
        events = self.client().calendar_view("2026-12-01T00:00:00Z", "2026-12-10T00:00:00Z")
        self.assertEqual([e["subject"] for e in events], ["Team meeting"])
        self.assertEqual((events[0]["start"], events[0]["location"], events[0]["organizer"]["name"], events[0]["allDay"]), ("2026-12-03T09:00:00Z", "Room 1", "Alice Example", False))
        wide = self.client().calendar_view("2026-12-01T00:00:00Z", "2027-01-01T00:00:00Z")
        self.assertEqual([e["subject"] for e in wide], ["Team meeting", "Holiday"])
        self.assertTrue(wide[1]["allDay"])


class WriteTests(Base):
    def test_a_draft_is_saved_never_sent(self):
        c = self.client()
        out = c.create_draft("Hello <World> & ümläut", "Line 1\nLine <2> & 3", to=["a@example.org", "b@example.org"], cc=["c@example.org"], bcc=["d@example.org"], importance="High")
        self.assertEqual(out["id"], "NEW1")
        d = self.fx.state.drafts[0]
        self.assertEqual((d["subject"], d["body"], d["body_type"]), ("Hello <World> & ümläut", "Line 1\nLine <2> & 3", "Text"))
        self.assertEqual(([a for _, a in d["to"]], [a for _, a in d["cc"]], d["bcc"]), (["a@example.org", "b@example.org"], ["c@example.org"], ["d@example.org"]))
        xml = self.fx.state.requests[-1][1]
        self.assertIn('MessageDisposition="SaveOnly"', xml)
        self.assertIn('DistinguishedFolderId Id="drafts"', xml)
        self.assertNotIn("SendOnly", xml)
        self.assertIn("<t:Importance>High</t:Importance>", xml)
        self.assertEqual(self.ops(), ["CreateItem"])

    def test_a_draft_without_recipients_and_an_html_draft(self):
        c = self.client()
        c.create_draft("No recipients yet", "text")
        c.create_draft("Rich", "<p>hi</p>", to=["a@example.org"], html=True)
        self.assertEqual([d["body_type"] for d in self.fx.state.drafts], ["Text", "HTML"])
        self.assertNotIn("ToRecipients", self.fx.state.requests[0][1])

    def test_a_reply_draft_references_the_original_and_is_saved_only(self):
        c = self.client()
        out = c.create_reply_draft("MSG2", "ckMSG2", "Yes, 12 is fine.", reply_all=True)
        d = self.fx.state.drafts[0]
        self.assertEqual((d["reply_to"], d["change_key"], d["reply_kind"], d["body_type"]), ("MSG2", "ckMSG2", "ReplyAllToItem", "Text"))
        self.assertTrue(d["body"].startswith("Yes, 12 is fine."))
        self.assertEqual(out["id"], "NEW1")
        self.assertIn('MessageDisposition="SaveOnly"', self.fx.state.requests[-1][1])
        c.create_reply_draft("MSG2", None, "plain reply")
        self.assertEqual(self.fx.state.drafts[1]["reply_kind"], "ReplyToItem")
        self.assertNotIn("ChangeKey", self.fx.state.requests[-1][1])

    def test_a_calendar_entry_is_created_without_invitations(self):
        c = self.client()
        out = c.create_event("Planning <1>", "2026-12-10T09:00:00Z", "2026-12-10T10:00:00Z", location="Room & Co", body="agenda", attendees=["a@example.org"])
        self.assertEqual(out["id"], "NEW1")
        xml = self.fx.state.requests[-1][1]
        self.assertIn('SendMeetingInvitations="SendToNone"', xml)
        self.assertIn("Planning &lt;1&gt;", xml)
        self.assertIn("Room &amp; Co", xml)
        self.assertEqual(self.fx.state.created_events[0]["attendees"], ["a@example.org"])
        self.assertNotIn("SendOnly", xml)


class ErrorTests(Base):
    def test_exchange_errors_carry_code_and_text(self):
        self.fx.state.fail_next = ("FindItem", "ErrorInvalidRestriction", "The restriction is not valid.")
        with self.assertRaises(ews.EwsError) as cm:
            self.client().find_items(subject_or_body="x")
        self.assertEqual(cm.exception.code, "ErrorInvalidRestriction")
        self.assertIn("The restriction is not valid", str(cm.exception))

    def test_a_soap_fault_is_explained(self):
        c = self.client()
        c.get_folder("inbox")
        import fake_exchange
        saved = fake_exchange.Handler.op_GetFolder
        fake_exchange.Handler.op_GetFolder = None          # the fake then answers HTTP 500 with a fault
        try:
            with self.assertRaises(ews.EwsError) as cm:
                c.get_folder("inbox")
        finally:
            fake_exchange.Handler.op_GetFolder = saved
        self.assertIn("fault", str(cm.exception))

    def test_non_xml_and_doctype_answers_are_refused(self):
        for data, word in ((b"<html>login page</html>", "no GetFolder result"), (b"plain text", "not XML"),
                           (b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><x/>', "DOCTYPE"),
                           (b'<?xml version="1.0"?><!DOCTYPE x SYSTEM "http://example.invalid/x.dtd"><x/>', "DOCTYPE")):
            with self.assertRaises(ews.EwsError) as cm:
                ews.parse_response(data, "GetFolder")
            self.assertIn(word, str(cm.exception))

    def test_a_missing_item_is_an_error(self):
        self.fx.state.fail_next = ("GetItem", "ErrorItemNotFound", "The specified object was not found in the store.")
        with self.assertRaises(ews.EwsError) as cm:
            self.client().get_item("GONE")
        self.assertEqual(cm.exception.code, "ErrorItemNotFound")


if __name__ == "__main__":
    unittest.main()

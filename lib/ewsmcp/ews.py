# SPDX-License-Identifier: GPL-2.0-or-later
"""Exchange Web Services client: SOAP over HTTPS with NTLM, for reading mail and calendar and for saving DRAFTS.

What it can do is deliberately narrow, and the narrowness is enforced twice (by what the methods build, and by check_request() on
every request before it leaves). There are two profiles:
  * "mcp" (what the MCP tools use): only GetFolder, FindFolder, FindItem, GetItem and CreateItem, and CreateItem only saves a message
    ("SaveOnly") or creates a calendar entry without notifying anybody ("SendToNone"). No way to send, move, change or delete anything.
  * "caldav" (only the CalDAV endpoint, where the user's own calendar app edits the user's calendar): additionally SyncFolderItems,
    UpdateItem and DeleteItem, restricted to calendar fields, never notifying anybody (SendToNone) and deleting only into the
    Deleted Items folder (recoverable). Messages cannot be created, sent or changed through it either.

Authentication is NTLMv2 on a kept-alive connection (NTLM authenticates the connection, not the request), see ntlm.py.
Credentials live in config/ews_credentials: {"url": "https://host/EWS/Exchange.asmx", "username": "...", "password": "...",
optional "domain", "proxy" (alias "http_proxy"), "ca_file", "version"}.

Python-3.5-safe: no f-strings.
"""
import sys
if __name__ == "__main__":
    sys.exit("ewsmcp.ews is a library module, not a standalone script")

import base64
import http.client
import json
import os
import socket
import ssl
import time
import urllib.parse
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

from . import ntlm
from .logger import get_logger

log = get_logger("ews")

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CREDENTIALS_PATH = os.path.join(_ROOT, "config", "ews_credentials")

NS_M = "http://schemas.microsoft.com/exchange/services/2006/messages"
NS_T = "http://schemas.microsoft.com/exchange/services/2006/types"
NS_S = "http://schemas.xmlsoap.org/soap/envelope/"
DEFAULT_VERSION = "Exchange2010_SP2"
MAX_RESPONSE = 12 * 1024 * 1024
ALLOWED_OPERATIONS = ("GetFolder", "FindFolder", "FindItem", "GetItem", "CreateItem")
CALDAV_OPERATIONS = ALLOWED_OPERATIONS + ("SyncFolderItems", "UpdateItem", "DeleteItem")
CALENDAR_FIELDS = ("item:Subject", "item:Body", "item:Sensitivity", "item:Categories", "item:ReminderIsSet", "item:ReminderMinutesBeforeStart",
                   "calendar:Start", "calendar:End", "calendar:IsAllDayEvent", "calendar:LegacyFreeBusyStatus", "calendar:Location",
                   "calendar:RequiredAttendees", "calendar:OptionalAttendees", "calendar:Recurrence", "calendar:StartTimeZone", "calendar:EndTimeZone")
VERSIONS = ("Exchange2007_SP1", "Exchange2010", "Exchange2010_SP1", "Exchange2010_SP2", "Exchange2013", "Exchange2013_SP1")


class EwsError(Exception):
    """Exchange answered with an error (or something that is not EWS)."""

    def __init__(self, message, code=None):
        Exception.__init__(self, message)
        self.code = code


class ConfigError(EwsError):
    """config/ews_credentials is missing or incomplete."""


class AuthError(EwsError):
    """Exchange refused the login."""


class Unreachable(EwsError):
    """No (usable) answer from the server: network, TLS, timeout."""


class Refused(EwsError):
    """This module's own filter refused to send the request."""


# -- configuration -----------------------------------------------------------------------------------------------------

def load_config(path=None):
    path = path or CREDENTIALS_PATH
    try:
        with open(path) as f:
            data = json.load(f)
    except OSError:
        raise ConfigError("The Exchange login is not configured: create config/ews_credentials (see config/ews_credentials.example).")
    except ValueError:
        raise ConfigError("config/ews_credentials is not valid JSON.")
    if not isinstance(data, dict):
        raise ConfigError("config/ews_credentials must be a JSON object.")
    cfg = dict((k, str(data[k]).strip()) for k in ("url", "username", "password", "domain", "proxy", "ca_file", "version", "timezone") if data.get(k) not in (None, ""))
    for key in ("url", "username", "password"):
        if not cfg.get(key) or cfg[key].upper().startswith("YOUR-"):
            raise ConfigError("config/ews_credentials: {0} is missing or still the example placeholder.".format(key))
    if "proxy" not in cfg and str(data.get("http_proxy") or "").strip():      # alias
        cfg["proxy"] = str(data["http_proxy"]).strip()
    parts = urllib.parse.urlsplit(cfg["url"])
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ConfigError("config/ews_credentials: url must look like https://host/EWS/Exchange.asmx")
    if ":" in cfg["username"]:
        raise ConfigError("config/ews_credentials: the username must not contain a colon.")
    if os.environ.get("EWS_PROXY", "").strip():          # for tests and odd networks: overrides the file
        cfg["proxy"] = os.environ["EWS_PROXY"].strip()
    cfg.setdefault("version", DEFAULT_VERSION)
    if cfg["version"] not in VERSIONS:
        raise ConfigError("config/ews_credentials: version must be one of {0}".format(", ".join(VERSIONS)))
    return cfg


def credential_files():
    return (CREDENTIALS_PATH,)


# -- the request filter ------------------------------------------------------------------------------------------------

def _local(tag):
    return tag.rsplit("}", 1)[-1]


def check_request(envelope, profile="mcp"):
    """Raise Refused unless this SOAP envelope is one of the harmless operations of the profile. Returns the operation name."""
    if profile not in ("mcp", "caldav"):
        raise Refused("refused: unknown profile")
    try:
        root = ET.fromstring(envelope if isinstance(envelope, bytes) else envelope.encode("utf-8"))
    except ET.ParseError:
        raise Refused("refused: the request is not well-formed XML")
    body = next((c for c in root if _local(c.tag) == "Body"), None)
    ops = list(body) if body is not None else []
    if len(ops) != 1:
        raise Refused("refused: a request must contain exactly one operation")
    op = ops[0]
    name = _local(op.tag)
    allowed = CALDAV_OPERATIONS if profile == "caldav" else ALLOWED_OPERATIONS
    if name not in allowed:
        raise Refused("refused: operation {0} is not allowed (only {1})".format(name, ", ".join(allowed)))
    if name == "CreateItem":
        disposition = op.get("MessageDisposition")
        invitations = op.get("SendMeetingInvitations")
        items = next((c for c in op if _local(c.tag) == "Items"), None)
        kinds = [_local(i.tag) for i in (list(items) if items is not None else [])]
        if not kinds:
            raise Refused("refused: CreateItem without an item")
        for kind in kinds:
            if kind in ("Message", "ReplyToItem", "ReplyAllToItem", "ForwardItem") and profile == "mcp":
                if disposition != "SaveOnly":
                    raise Refused("refused: a message may only be saved (MessageDisposition=SaveOnly), never sent")
            elif kind == "CalendarItem":
                if invitations != "SendToNone":
                    raise Refused("refused: a calendar entry may only be created without invitations (SendMeetingInvitations=SendToNone)")
            else:
                raise Refused("refused: CreateItem of {0} is not allowed".format(kind))
        if disposition not in (None, "SaveOnly") or invitations not in (None, "SendToNone"):
            raise Refused("refused: this CreateItem could send something")
        if profile == "caldav" and disposition is not None:
            raise Refused("refused: the calendar endpoint creates calendar entries only")
    elif name == "UpdateItem":
        if op.get("SendMeetingInvitationsOrCancellations") != "SendToNone":
            raise Refused("refused: an update must not notify anybody (SendMeetingInvitationsOrCancellations=SendToNone)")
        if op.get("MessageDisposition") not in (None, "SaveOnly") or op.get("ConflictResolution") not in (None, "AlwaysOverwrite", "AutoResolve", "NeverOverwrite"):
            raise Refused("refused: this UpdateItem could send something")
        updates = [e for e in op.iter() if _local(e.tag) in ("SetItemField", "DeleteItemField", "AppendToItemField")]
        if not updates:
            raise Refused("refused: UpdateItem without a change")
        for u in updates:
            if _local(u.tag) == "AppendToItemField":
                raise Refused("refused: AppendToItemField is not allowed")
            uri = next((c for c in u if _local(c.tag) == "FieldURI"), None)
            if uri is None or uri.get("FieldURI") not in CALENDAR_FIELDS:
                raise Refused("refused: only calendar fields may be changed")
    elif name == "DeleteItem":
        if op.get("DeleteType") != "MoveToDeletedItems":
            raise Refused("refused: items are only moved to Deleted Items (DeleteType=MoveToDeletedItems)")
        if op.get("SendMeetingCancellations") != "SendToNone":
            raise Refused("refused: a deletion must not notify anybody (SendMeetingCancellations=SendToNone)")
    return name


# -- the connection ------------------------------------------------------------------------------------------------------

class Connection(object):
    """One HTTPS connection to the EWS endpoint with NTLM authentication, re-done when the server drops it."""

    def __init__(self, cfg, timeout=25.0):
        self.cfg, self.timeout = cfg, timeout
        parts = urllib.parse.urlsplit(cfg["url"])
        self.scheme, self.host, self.port = parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)
        self.path = parts.path or "/"
        if parts.query:
            self.path += "?" + parts.query
        self._conn = None
        self._authenticated = False
        self._pending_type3 = None

    def close(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
        self._conn, self._authenticated = None, False

    def _connect(self):
        self.close()
        try:
            proxy = urllib.parse.urlsplit(self.cfg["proxy"]) if self.cfg.get("proxy") else None
            if self.scheme == "https":
                context = ssl.create_default_context(cafile=self.cfg.get("ca_file"))
                target = (proxy.hostname, proxy.port or 3128) if proxy else (self.host, self.port)
                conn = http.client.HTTPSConnection(target[0], target[1], timeout=self.timeout, context=context)
                if proxy:
                    tunnel_headers = {}
                    if proxy.username:
                        login = "{0}:{1}".format(urllib.parse.unquote(proxy.username), urllib.parse.unquote(proxy.password or ""))
                        tunnel_headers["Proxy-Authorization"] = "Basic " + base64.b64encode(login.encode("utf-8")).decode("ascii")
                    conn.set_tunnel(self.host, self.port, headers=tunnel_headers)
            else:
                conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
            conn.connect()
        except (OSError, http.client.HTTPException) as e:
            raise Unreachable("cannot connect to {0}: {1}: {2}".format(self.host, type(e).__name__, e))
        self._conn, self._authenticated = conn, False

    def _exchange(self, body, authorization=None):
        headers = {"Content-Type": "text/xml; charset=utf-8", "Accept": "text/xml", "User-Agent": "ewsmcp/0.1", "Connection": "keep-alive"}
        if authorization:
            headers["Authorization"] = authorization
        self._conn.request("POST", self.path, body=body, headers=headers)
        resp = self._conn.getresponse()
        data = resp.read(MAX_RESPONSE + 1)
        if len(data) > MAX_RESPONSE:
            raise EwsError("the answer is larger than {0} MB".format(MAX_RESPONSE // (1024 * 1024)))
        return resp.status, resp, data

    def _handshake(self):
        """Authenticate the current connection (three messages). Raises AuthError if the login is refused."""
        type1 = ntlm.negotiate_message()
        status, resp, _ = self._exchange(b"", ntlm.header_value(type1))
        if status != 401:
            if status == 200:
                self._authenticated = True      # the server did not ask: nothing to do
                return
            raise EwsError("unexpected HTTP {0} at the start of the NTLM handshake".format(status))
        challenge = None
        offered = []
        for value in resp.msg.get_all("WWW-Authenticate") or []:
            offered.append(value.split(None, 1)[0] if value.strip() else "")
            token = ntlm.parse_header(value)
            if token:
                challenge = token
        if challenge is None:
            raise AuthError("the server does not offer NTLM (it offers: {0})".format(", ".join(offered) or "nothing"))
        self._pending_type3 = ntlm.authenticate_message(challenge, self.cfg["username"], self.cfg["password"], self.cfg.get("domain", ""),
                                                        socket.gethostname().split(".")[0].upper()[:15])

    def post(self, body, idempotent=True):
        """POST a SOAP body and return the answer's bytes. `idempotent` requests may be repeated once if the connection was
        dropped; a request that creates something never is (a lost answer is not a failed request)."""
        if isinstance(body, str):
            body = body.encode("utf-8")
        attempts = 2 if idempotent else 1
        last = None
        for attempt in range(attempts):
            try:
                if self._conn is None:
                    self._connect()
                return self._post_authenticated(body)
            except (OSError, http.client.HTTPException) as e:
                last = e
                self.close()
                if attempt + 1 < attempts:
                    continue
                raise Unreachable("lost the connection to {0}: {1}: {2}".format(self.host, type(e).__name__, e))
        raise Unreachable("lost the connection to {0}: {1}".format(self.host, last))

    def _post_authenticated(self, body):
        if not self._authenticated:
            self._handshake()
            if not self._authenticated:
                status, _resp, data = self._exchange(body, ntlm.header_value(self._pending_type3))
                if status == 401:
                    raise AuthError("Exchange refused the login for {0} (wrong user name or password, or the account is locked)".format(self.cfg["username"]))
                self._authenticated = True
                return self._finish(status, data)
        status, _resp, data = self._exchange(body)
        if status == 401:                       # the server forgot the connection's login: once more from the start
            self._authenticated = False
            self._handshake()
            status, _resp, data = self._exchange(body, ntlm.header_value(self._pending_type3))
            if status == 401:
                raise AuthError("Exchange refused the login for {0}".format(self.cfg["username"]))
            self._authenticated = True
        return self._finish(status, data)

    def _finish(self, status, data):
        if status == 200:
            return data
        text = data[:600].decode("utf-8", "replace")
        if status in (500, 400):
            return data                          # a SOAP fault carries the reason: the caller parses it
        if status == 403:
            raise EwsError("HTTP 403 from Exchange (access to EWS refused for this account?): {0}".format(" ".join(text.split())[:200]))
        raise EwsError("HTTP {0} from Exchange: {1}".format(status, " ".join(text.split())[:200]))


# -- building requests -------------------------------------------------------------------------------------------------------

def envelope(operation_xml, version):
    return ('<?xml version="1.0" encoding="utf-8"?>'
            '<soap:Envelope xmlns:soap="{s}" xmlns:t="{t}" xmlns:m="{m}">'
            '<soap:Header><t:RequestServerVersion Version="{v}"/></soap:Header>'
            '<soap:Body>{op}</soap:Body></soap:Envelope>').format(s=NS_S, t=NS_T, m=NS_M, v=version, op=operation_xml)


def folder_id(folder):
    """DistinguishedFolderId for a well-known name (inbox, drafts, sentitems, calendar, ...), else a FolderId."""
    if folder in DISTINGUISHED:
        return '<t:DistinguishedFolderId Id="{0}"/>'.format(folder)
    return "<t:FolderId Id={0}/>".format(quoteattr(folder))


DISTINGUISHED = ("inbox", "drafts", "sentitems", "deleteditems", "junkemail", "outbox", "calendar", "msgfolderroot", "archive")


def field(uri):
    return '<t:FieldURI FieldURI="{0}"/>'.format(uri)


def mailbox(address):
    return "<t:Mailbox><t:EmailAddress>{0}</t:EmailAddress></t:Mailbox>".format(escape(address))


# -- parsing answers ---------------------------------------------------------------------------------------------------------

def parse_response(data, operation):
    """The ResponseMessage element of a successful answer; raises EwsError with Exchange's own words otherwise."""
    if b"<!DOCTYPE" in data[:2000] or b"<!ENTITY" in data[:5000]:
        raise EwsError("the answer contains a DOCTYPE, which EWS never sends: refusing to parse it")
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise EwsError("the answer is not XML (is the URL really the EWS endpoint?): {0!r}".format(data[:100]))
    fault = next((e for e in root.iter() if _local(e.tag) == "Fault"), None)
    if fault is not None:
        text = " ".join((next((c.text for c in fault if _local(c.tag) == "faultstring"), "") or "").split())
        code = next((e.text for e in root.iter() if _local(e.tag) == "ResponseCode"), None)
        raise EwsError("Exchange returned a fault: {0}".format(text[:300] or "(no text)"), code)
    message = next((e for e in root.iter() if _local(e.tag) == operation + "ResponseMessage"), None)
    if message is None:
        raise EwsError("the answer has no {0} result".format(operation))
    if message.get("ResponseClass") == "Error":
        code = next((c.text for c in message if _local(c.tag) == "ResponseCode"), None)
        text = " ".join((next((c.text for c in message if _local(c.tag) == "MessageText"), "") or "").split())
        raise EwsError("Exchange: {0}: {1}".format(code or "error", text[:300]), code)
    return message


def parse_messages(data, operation):
    """Every <XResponseMessage> of an answer as the element, or as an EwsError for the ones that failed."""
    if b"<!DOCTYPE" in data[:2000] or b"<!ENTITY" in data[:5000]:
        raise EwsError("the answer contains a DOCTYPE, which EWS never sends: refusing to parse it")
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise EwsError("the answer is not XML (is the URL really the EWS endpoint?): {0!r}".format(data[:100]))
    fault = next((e for e in root.iter() if _local(e.tag) == "Fault"), None)
    if fault is not None:
        text = " ".join((next((c.text for c in fault if _local(c.tag) == "faultstring"), "") or "").split())
        raise EwsError("Exchange returned a fault: {0}".format(text[:300] or "(no text)"))
    out = []
    for m in (e for e in root.iter() if _local(e.tag) == operation + "ResponseMessage"):
        if m.get("ResponseClass") == "Error":
            code = next((c.text for c in m if _local(c.tag) == "ResponseCode"), None)
            msg = " ".join((next((c.text for c in m if _local(c.tag) == "MessageText"), "") or "").split())
            out.append(EwsError("Exchange: {0}: {1}".format(code or "error", msg[:300]), code))
        else:
            out.append(m)
    if not out:
        raise EwsError("the answer has no {0} result".format(operation))
    return out


def child(elem, name):
    return next((c for c in elem if _local(c.tag) == name), None)


def text(elem, name, default=""):
    c = child(elem, name)
    return (c.text or default) if c is not None else default


def children(elem, name):
    return [c for c in elem if _local(c.tag) == name]


def mailbox_dict(elem):
    """{'name': ..., 'address': ...} from <t:Mailbox> or a wrapper of one (From, Organizer, ...)."""
    if elem is None:
        return None
    box = elem if _local(elem.tag) == "Mailbox" else child(elem, "Mailbox")
    if box is None:
        return None
    return {"name": text(box, "Name"), "address": text(box, "EmailAddress")}


def mailbox_list(elem):
    return [mailbox_dict(m) for m in children(elem, "Mailbox")] if elem is not None else []


# -- the operations --------------------------------------------------------------------------------------------------------------

# -- calendar items ----------------------------------------------------------------------------------------------------------------------------

INDEX_PROPS = ("calendar:UID", "calendar:Start", "calendar:End", "calendar:IsAllDayEvent", "calendar:CalendarItemType", "calendar:IsRecurring", "calendar:LastOccurrence")
DETAIL_PROPS = ("item:Subject", "item:Body", "item:Sensitivity", "item:Categories", "item:ReminderIsSet", "item:ReminderMinutesBeforeStart", "item:LastModifiedTime",
                "item:DateTimeCreated", "calendar:UID", "calendar:DateTimeStamp", "calendar:Start", "calendar:End", "calendar:OriginalStart", "calendar:IsAllDayEvent",
                "calendar:LegacyFreeBusyStatus", "calendar:Location", "calendar:IsMeeting", "calendar:IsCancelled", "calendar:IsRecurring", "calendar:CalendarItemType",
                "calendar:MyResponseType", "calendar:Organizer", "calendar:RequiredAttendees", "calendar:OptionalAttendees", "calendar:AppointmentSequenceNumber",
                "calendar:Recurrence", "calendar:ModifiedOccurrences", "calendar:DeletedOccurrences", "calendar:StartTimeZone", "calendar:EndTimeZone")
MAX_BATCH = 20


def _attendees(elem):
    out = []
    for a in (children(elem, "Attendee") if elem is not None else []):
        box = child(a, "Mailbox")
        out.append({"name": text(box, "Name") if box is not None else "", "address": text(box, "EmailAddress") if box is not None else "",
                    "response": text(a, "ResponseType")})
    return out


def parse_recurrence(rec):
    """EWS <t:Recurrence> -> {'pattern': 'Weekly', 'interval': 2, 'days': ['Friday'], ..., 'range': {'type': 'EndDate', 'start': '2026-06-26', ...}}."""
    if rec is None or not len(rec):
        return None
    pat, rng = rec[0], (rec[1] if len(rec) > 1 else None)
    name = _local(pat.tag)
    if not name.endswith("Recurrence"):
        return None
    out = {"pattern": name[:-len("Recurrence")]}
    for c in pat:
        key = _local(c.tag)
        val = (c.text or "").strip()
        if key in ("Interval", "DayOfMonth", "NumberOfOccurrences"):
            out[{"Interval": "interval", "DayOfMonth": "day_of_month", "NumberOfOccurrences": "count"}[key]] = int(val)
        elif key == "DaysOfWeek":
            out["days"] = val.split()
        elif key == "FirstDayOfWeek":
            out["first_day"] = val
        elif key == "DayOfWeekIndex":
            out["index"] = val
        elif key == "Month":
            out["month"] = val
    out.setdefault("interval", 1)
    r = {"type": "NoEnd"}
    if rng is not None:
        r["type"] = _local(rng.tag)[:-len("Recurrence")]
        for c in rng:
            key = _local(c.tag)
            val = (c.text or "").strip()
            if key == "StartDate":
                r["start"] = val[:10]
            elif key == "EndDate":
                r["end"] = val[:10]
            elif key == "NumberOfOccurrences":
                r["count"] = int(val)
    out["range"] = r
    return out


def parse_calendar_item(m):
    """One <t:CalendarItem> element as a plain dict (times are UTC ISO strings as Exchange gives them)."""
    iid = child(m, "ItemId")
    tz = child(m, "StartTimeZone")
    tz_end = child(m, "EndTimeZone")
    body = child(m, "Body")
    modified = []
    mo = child(m, "ModifiedOccurrences")
    for o in (children(mo, "Occurrence") if mo is not None else []):
        oid = child(o, "ItemId")
        modified.append({"id": oid.get("Id") if oid is not None else None, "changekey": oid.get("ChangeKey") if oid is not None else None,
                         "start": text(o, "Start"), "end": text(o, "End"), "original_start": text(o, "OriginalStart")})
    deleted = []
    do = child(m, "DeletedOccurrences")
    for o in (children(do, "DeletedOccurrence") if do is not None else []):
        deleted.append(text(o, "Start"))
    last = child(m, "LastOccurrence")
    cats = child(m, "Categories")
    return {
        "id": iid.get("Id") if iid is not None else None, "changekey": iid.get("ChangeKey") if iid is not None else None,
        "uid": text(m, "UID"), "subject": text(m, "Subject"), "body": (body.text or "") if body is not None else "",
        "location": text(m, "Location"), "start": text(m, "Start"), "end": text(m, "End"), "original_start": text(m, "OriginalStart"),
        "all_day": text(m, "IsAllDayEvent") == "true", "tz_id": tz.get("Id") if tz is not None else None, "tz_name": tz.get("Name") if tz is not None else None, "tz_end_id": tz_end.get("Id") if tz_end is not None else None,
        "sensitivity": text(m, "Sensitivity", "Normal"), "reminder_set": text(m, "ReminderIsSet") == "true",
        "reminder_minutes": int(text(m, "ReminderMinutesBeforeStart", "0") or 0), "free_busy": text(m, "LegacyFreeBusyStatus", "Busy"),
        "is_meeting": text(m, "IsMeeting") == "true", "is_cancelled": text(m, "IsCancelled") == "true", "is_recurring": text(m, "IsRecurring") == "true",
        "type": text(m, "CalendarItemType"), "my_response": text(m, "MyResponseType"), "organizer": mailbox_dict(child(m, "Organizer")),
        "required": _attendees(child(m, "RequiredAttendees")), "optional": _attendees(child(m, "OptionalAttendees")),
        "sequence": int(text(m, "AppointmentSequenceNumber", "0") or 0), "recurrence": parse_recurrence(child(m, "Recurrence")),
        "modified": modified, "deleted": deleted, "last_occurrence_end": text(last, "End") if last is not None else "",
        "categories": [c.text or "" for c in cats] if cats is not None else [], "last_modified": text(m, "LastModifiedTime"), "created": text(m, "DateTimeCreated"),
        "stamp": text(m, "DateTimeStamp"),
    }


# -- building calendar items from a calconv.Event --------------------------------------------------------------------------------------------

def _utc(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _zone_xml(tag, zone):
    if zone is None or zone.windows_id == "Coordinated Universal Time" or zone.iana == "UTC":
        return '<t:{0} Id="UTC"/>'.format(tag)
    return "<t:{0} Id={1}/>".format(tag, quoteattr(zone.windows_id))


def _attendees_xml(tag, people):
    if not people:
        return ""
    return "<t:{0}>{1}</t:{0}>".format(tag, "".join("<t:Attendee>{0}</t:Attendee>".format(
        "<t:Mailbox><t:Name>{n}</t:Name><t:EmailAddress>{a}</t:EmailAddress></t:Mailbox>".format(n=escape(p.get("name") or p["address"]), a=escape(p["address"]))) for p in people))


def recurrence_xml(rec):
    """EWS <t:Recurrence> for a recurrence dict (the form parse_recurrence returns)."""
    pat = rec["pattern"]
    parts = []
    if pat == "Daily":
        parts.append("<t:Interval>{0}</t:Interval>".format(rec["interval"]))
    elif pat == "Weekly":
        parts.append("<t:Interval>{0}</t:Interval><t:DaysOfWeek>{1}</t:DaysOfWeek><t:FirstDayOfWeek>{2}</t:FirstDayOfWeek>".format(
            rec["interval"], " ".join(rec["days"]), rec.get("first_day", "Monday")))
    elif pat == "AbsoluteMonthly":
        parts.append("<t:Interval>{0}</t:Interval><t:DayOfMonth>{1}</t:DayOfMonth>".format(rec["interval"], rec["day_of_month"]))
    elif pat == "RelativeMonthly":
        parts.append("<t:Interval>{0}</t:Interval><t:DaysOfWeek>{1}</t:DaysOfWeek><t:DayOfWeekIndex>{2}</t:DayOfWeekIndex>".format(
            rec["interval"], " ".join(rec["days"]), rec["index"]))
    elif pat == "AbsoluteYearly":
        parts.append("<t:DayOfMonth>{0}</t:DayOfMonth><t:Month>{1}</t:Month>".format(rec["day_of_month"], rec["month"]))
    elif pat == "RelativeYearly":
        parts.append("<t:DaysOfWeek>{0}</t:DaysOfWeek><t:DayOfWeekIndex>{1}</t:DayOfWeekIndex><t:Month>{2}</t:Month>".format(
            " ".join(rec["days"]), rec["index"], rec["month"]))
    else:
        raise EwsError("unknown recurrence pattern {0}".format(pat))
    rng = rec["range"]
    if rng["type"] == "Numbered":
        r = "<t:NumberedRecurrence><t:StartDate>{0}</t:StartDate><t:NumberOfOccurrences>{1}</t:NumberOfOccurrences></t:NumberedRecurrence>".format(rng["start"], rng["count"])
    elif rng["type"] == "EndDate":
        r = "<t:EndDateRecurrence><t:StartDate>{0}</t:StartDate><t:EndDate>{1}</t:EndDate></t:EndDateRecurrence>".format(rng["start"], rng["end"])
    else:
        r = "<t:NoEndRecurrence><t:StartDate>{0}</t:StartDate></t:NoEndRecurrence>".format(rng["start"])
    return "<t:Recurrence><t:{0}Recurrence>{1}</t:{0}Recurrence>{2}</t:Recurrence>".format(pat, "".join(parts), r)


def calendar_item_xml(ev):
    """<t:CalendarItem> for a new item (child order follows the schema)."""
    x = ["<t:CalendarItem><t:Subject>{0}</t:Subject>".format(escape(ev.summary))]
    x.append("<t:Sensitivity>{0}</t:Sensitivity>".format(ev.sensitivity))
    x.append('<t:Body BodyType="Text">{0}</t:Body>'.format(escape(ev.description)))
    if ev.categories:
        x.append("<t:Categories>{0}</t:Categories>".format("".join("<t:String>{0}</t:String>".format(escape(c)) for c in ev.categories)))
    x.append("<t:ReminderIsSet>{0}</t:ReminderIsSet>".format("true" if ev.reminder_minutes is not None else "false"))
    if ev.reminder_minutes is not None:
        x.append("<t:ReminderMinutesBeforeStart>{0}</t:ReminderMinutesBeforeStart>".format(ev.reminder_minutes))
    if ev.uid:
        x.append("<t:UID>{0}</t:UID>".format(escape(ev.uid)))
    x.append("<t:Start>{0}</t:Start><t:End>{1}</t:End>".format(_utc(ev.start), _utc(ev.end)))
    x.append("<t:IsAllDayEvent>{0}</t:IsAllDayEvent>".format("true" if ev.all_day else "false"))
    x.append("<t:LegacyFreeBusyStatus>{0}</t:LegacyFreeBusyStatus>".format(ev.free_busy))
    if ev.location:
        x.append("<t:Location>{0}</t:Location>".format(escape(ev.location)))
    x.append(_attendees_xml("RequiredAttendees", ev.required))
    x.append(_attendees_xml("OptionalAttendees", ev.optional))
    if ev.recurrence:
        x.append(recurrence_xml(ev.recurrence))
    x.append(_zone_xml("StartTimeZone", ev.zone))
    x.append(_zone_xml("EndTimeZone", ev.zone))
    x.append("</t:CalendarItem>")
    return "".join(x)


def _set(uri, element_xml):
    return '<t:SetItemField>{0}<t:CalendarItem>{1}</t:CalendarItem></t:SetItemField>'.format(field(uri), element_xml)


def _delete(uri):
    return "<t:DeleteItemField>{0}</t:DeleteItemField>".format(field(uri))


def calendar_set_fields(ev, with_recurrence=True, with_attendees=True):
    """UpdateItem change elements that make an existing item match the Event."""
    out = [_set("item:Subject", "<t:Subject>{0}</t:Subject>".format(escape(ev.summary))),
           _set("item:Sensitivity", "<t:Sensitivity>{0}</t:Sensitivity>".format(ev.sensitivity)),
           _set("item:Body", '<t:Body BodyType="Text">{0}</t:Body>'.format(escape(ev.description))),
           _set("calendar:Start", "<t:Start>{0}</t:Start>".format(_utc(ev.start))),
           _set("calendar:End", "<t:End>{0}</t:End>".format(_utc(ev.end))),
           _set("calendar:IsAllDayEvent", "<t:IsAllDayEvent>{0}</t:IsAllDayEvent>".format("true" if ev.all_day else "false")),
           _set("calendar:LegacyFreeBusyStatus", "<t:LegacyFreeBusyStatus>{0}</t:LegacyFreeBusyStatus>".format(ev.free_busy)),
           _set("calendar:StartTimeZone", _zone_xml("StartTimeZone", ev.zone)),
           _set("calendar:EndTimeZone", _zone_xml("EndTimeZone", ev.zone))]
    out.append(_set("calendar:Location", "<t:Location>{0}</t:Location>".format(escape(ev.location))) if ev.location else _delete("calendar:Location"))
    out.append(_set("item:Categories", "<t:Categories>{0}</t:Categories>".format("".join("<t:String>{0}</t:String>".format(escape(c)) for c in ev.categories))) if ev.categories else _delete("item:Categories"))
    if ev.reminder_minutes is not None:
        out.append(_set("item:ReminderIsSet", "<t:ReminderIsSet>true</t:ReminderIsSet>"))
        out.append(_set("item:ReminderMinutesBeforeStart", "<t:ReminderMinutesBeforeStart>{0}</t:ReminderMinutesBeforeStart>".format(ev.reminder_minutes)))
    else:
        out.append(_set("item:ReminderIsSet", "<t:ReminderIsSet>false</t:ReminderIsSet>"))
    if with_attendees:
        out.append(_set("calendar:RequiredAttendees", _attendees_xml("RequiredAttendees", ev.required)) if ev.required else _delete("calendar:RequiredAttendees"))
        out.append(_set("calendar:OptionalAttendees", _attendees_xml("OptionalAttendees", ev.optional)) if ev.optional else _delete("calendar:OptionalAttendees"))
    if with_recurrence:
        out.append(_set("calendar:Recurrence", recurrence_xml(ev.recurrence)) if ev.recurrence else _delete("calendar:Recurrence"))
    return out


class Ews(object):
    def __init__(self, cfg=None, connection=None, profile="mcp"):
        self.cfg = cfg or load_config()
        self.conn = connection or Connection(self.cfg)
        self.profile = profile

    def close(self):
        self.conn.close()

    def _send(self, operation_xml, idempotent):
        body = envelope(operation_xml, self.cfg["version"])
        operation = check_request(body, self.profile)
        started = time.time()
        data = self.conn.post(body, idempotent=idempotent)
        log.info("EWS %s -> %d bytes in %.2fs", operation, len(data), time.time() - started)
        return data, operation

    def call(self, operation_xml, idempotent=True):
        data, operation = self._send(operation_xml, idempotent)
        return parse_response(data, operation)

    def call_multi(self, operation_xml, idempotent=True):
        """Like call(), for operations that answer once per item: a list with one ResponseMessage element, or an EwsError, per item."""
        data, operation = self._send(operation_xml, idempotent)
        return parse_messages(data, operation)

    def get_folder(self, folder="inbox"):
        msg = self.call('<m:GetFolder><m:FolderShape><t:BaseShape>Default</t:BaseShape></m:FolderShape>'
                        '<m:FolderIds>{0}</m:FolderIds></m:GetFolder>'.format(folder_id(folder)))
        folders = child(msg, "Folders")
        found = [c for c in folders] if folders is not None else []
        if not found:
            raise EwsError("no such folder: {0}".format(folder))
        return self._folder(found[0])

    @staticmethod
    def _folder(f):
        fid = child(f, "FolderId")
        return {"id": fid.get("Id") if fid is not None else None, "name": text(f, "DisplayName"), "total": int(text(f, "TotalCount", "0") or 0),
                "unread": int(text(f, "UnreadCount", "0") or 0), "kind": _local(f.tag), "folderClass": text(f, "FolderClass")}

    def find_folders(self):
        msg = self.call('<m:FindFolder Traversal="Deep"><m:FolderShape><t:BaseShape>Default</t:BaseShape></m:FolderShape>'
                        '<m:ParentFolderIds><t:DistinguishedFolderId Id="msgfolderroot"/></m:ParentFolderIds></m:FindFolder>')
        root = child(msg, "RootFolder")
        folders = child(root, "Folders") if root is not None else None
        return [self._folder(f) for f in (folders if folders is not None else [])]

    def find_items(self, folder="inbox", subject_or_body=None, in_body=False, unread_only=False, since=None, until=None, limit=20, offset=0):
        """Newest first. since/until are UTC ISO strings. Returns {'items': [...], 'total': n, 'more': bool}."""
        limit = max(1, min(int(limit), 100))
        conditions = []
        if subject_or_body:
            parts = ['<t:Contains ContainmentMode="Substring" ContainmentComparison="IgnoreCase">{0}<t:Constant Value={1}/></t:Contains>'.format(
                field("item:Subject"), quoteattr(subject_or_body))]
            if in_body:
                parts.append('<t:Contains ContainmentMode="Substring" ContainmentComparison="IgnoreCase">{0}<t:Constant Value={1}/></t:Contains>'.format(
                    field("item:Body"), quoteattr(subject_or_body)))
            conditions.append(parts[0] if len(parts) == 1 else "<t:Or>{0}</t:Or>".format("".join(parts)))
        if unread_only:
            conditions.append('<t:IsEqualTo>{0}<t:FieldURIOrConstant><t:Constant Value="false"/></t:FieldURIOrConstant></t:IsEqualTo>'.format(field("message:IsRead")))
        if since:
            conditions.append('<t:IsGreaterThanOrEqualTo>{0}<t:FieldURIOrConstant><t:Constant Value={1}/></t:FieldURIOrConstant></t:IsGreaterThanOrEqualTo>'.format(
                field("item:DateTimeReceived"), quoteattr(since)))
        if until:
            conditions.append('<t:IsLessThan>{0}<t:FieldURIOrConstant><t:Constant Value={1}/></t:FieldURIOrConstant></t:IsLessThan>'.format(
                field("item:DateTimeReceived"), quoteattr(until)))
        restriction = ""
        if conditions:
            restriction = "<m:Restriction>{0}</m:Restriction>".format(conditions[0] if len(conditions) == 1 else "<t:And>{0}</t:And>".format("".join(conditions)))
        msg = self.call(
            '<m:FindItem Traversal="Shallow"><m:ItemShape><t:BaseShape>IdOnly</t:BaseShape><t:AdditionalProperties>{props}</t:AdditionalProperties></m:ItemShape>'
            '<m:IndexedPageItemView MaxEntriesReturned="{n}" Offset="{o}" BasePoint="Beginning"/>{r}'
            '<m:SortOrder><t:FieldOrder Order="Descending">{sort}</t:FieldOrder></m:SortOrder>'
            '<m:ParentFolderIds>{f}</m:ParentFolderIds></m:FindItem>'.format(
                props="".join(field(u) for u in ("item:Subject", "message:From", "item:DateTimeReceived", "message:IsRead", "item:HasAttachments", "item:Size", "item:Importance")),
                n=limit, o=int(offset), r=restriction, sort=field("item:DateTimeReceived"), f=folder_id(folder)))
        root = child(msg, "RootFolder")
        items_elem = child(root, "Items") if root is not None else None
        items = []
        for m in (items_elem if items_elem is not None else []):
            iid = child(m, "ItemId")
            items.append({"id": iid.get("Id") if iid is not None else None, "subject": text(m, "Subject"), "from": mailbox_dict(child(m, "From")),
                          "received": text(m, "DateTimeReceived"), "read": text(m, "IsRead") == "true", "hasAttachments": text(m, "HasAttachments") == "true",
                          "size": int(text(m, "Size", "0") or 0), "importance": text(m, "Importance")})
        total = int(root.get("TotalItemsInView", "0")) if root is not None else 0
        more = root is not None and root.get("IncludesLastItemInRange") == "false"
        return {"items": items, "total": total, "more": more}

    def get_item(self, item_id, body=True):
        props = ["item:Subject", "message:From", "message:ToRecipients", "message:CcRecipients", "item:DateTimeReceived", "item:DateTimeSent", "message:IsRead",
                 "item:HasAttachments", "item:Attachments", "item:Importance", "message:InternetMessageId", "item:Size"]
        if body:
            props.append("item:Body")
        msg = self.call('<m:GetItem><m:ItemShape><t:BaseShape>IdOnly</t:BaseShape><t:BodyType>Text</t:BodyType><t:AdditionalProperties>{0}</t:AdditionalProperties>'
                        '</m:ItemShape><m:ItemIds><t:ItemId Id={1}/></m:ItemIds></m:GetItem>'.format("".join(field(u) for u in props), quoteattr(item_id)))
        items = child(msg, "Items")
        m = [c for c in items][0] if items is not None and len(items) else None
        if m is None:
            raise EwsError("no such item")
        iid = child(m, "ItemId")
        attachments = []
        for a in (child(m, "Attachments") if child(m, "Attachments") is not None else []):
            attachments.append({"name": text(a, "Name"), "type": text(a, "ContentType"), "size": int(text(a, "Size", "0") or 0), "kind": _local(a.tag)})
        body_elem = child(m, "Body")
        return {"id": iid.get("Id") if iid is not None else None, "changeKey": iid.get("ChangeKey") if iid is not None else None,
                "kind": _local(m.tag), "subject": text(m, "Subject"), "from": mailbox_dict(child(m, "From")),
                "to": mailbox_list(child(m, "ToRecipients")), "cc": mailbox_list(child(m, "CcRecipients")), "received": text(m, "DateTimeReceived"),
                "sent": text(m, "DateTimeSent"), "read": text(m, "IsRead") == "true", "hasAttachments": text(m, "HasAttachments") == "true",
                "attachments": attachments, "importance": text(m, "Importance"), "messageId": text(m, "InternetMessageId"), "size": int(text(m, "Size", "0") or 0),
                "body": (body_elem.text or "") if body_elem is not None else None, "bodyType": body_elem.get("BodyType") if body_elem is not None else None}

    def create_draft(self, subject, body, to=(), cc=(), bcc=(), importance="Normal", html=False):
        """Save a new message in the Drafts folder. Nothing is sent."""
        recipients = "".join("<t:{0}>{1}</t:{0}>".format(tag, "".join(mailbox(a) for a in addrs)) for tag, addrs in
                             (("ToRecipients", to), ("CcRecipients", cc), ("BccRecipients", bcc)) if addrs)
        msg = self.call('<m:CreateItem MessageDisposition="SaveOnly"><m:SavedItemFolderId><t:DistinguishedFolderId Id="drafts"/></m:SavedItemFolderId>'
                        '<m:Items><t:Message><t:Subject>{s}</t:Subject><t:Body BodyType="{bt}">{b}</t:Body><t:Importance>{i}</t:Importance>{r}</t:Message></m:Items></m:CreateItem>'.format(
                            s=escape(subject), bt="HTML" if html else "Text", b=escape(body), i=importance, r=recipients), idempotent=False)
        return self._created(msg)

    def create_reply_draft(self, item_id, change_key, body, reply_all=False, html=False):
        """Save a reply (quoting the original) in the Drafts folder. Nothing is sent."""
        tag = "ReplyAllToItem" if reply_all else "ReplyToItem"
        msg = self.call('<m:CreateItem MessageDisposition="SaveOnly"><m:SavedItemFolderId><t:DistinguishedFolderId Id="drafts"/></m:SavedItemFolderId>'
                        '<m:Items><t:{tag}><t:ReferenceItemId Id={i}{ck}/><t:NewBodyContent BodyType="{bt}">{b}</t:NewBodyContent></t:{tag}></m:Items></m:CreateItem>'.format(
                            tag=tag, i=quoteattr(item_id), ck=" ChangeKey={0}".format(quoteattr(change_key)) if change_key else "",
                            bt="HTML" if html else "Text", b=escape(body)), idempotent=False)
        return self._created(msg)

    @staticmethod
    def _created(msg):
        items = child(msg, "Items")
        m = [c for c in items][0] if items is not None and len(items) else None
        iid = child(m, "ItemId") if m is not None else None
        return {"id": iid.get("Id") if iid is not None else None, "changeKey": iid.get("ChangeKey") if iid is not None else None}

    def calendar_view(self, start_utc, end_utc, limit=50):
        limit = max(1, min(int(limit), 200))
        msg = self.call('<m:FindItem Traversal="Shallow"><m:ItemShape><t:BaseShape>IdOnly</t:BaseShape><t:AdditionalProperties>{props}</t:AdditionalProperties></m:ItemShape>'
                        '<m:CalendarView StartDate={a} EndDate={b} MaxEntriesReturned="{n}"/><m:ParentFolderIds><t:DistinguishedFolderId Id="calendar"/></m:ParentFolderIds></m:FindItem>'.format(
                            props="".join(field(u) for u in ("item:Subject", "calendar:Start", "calendar:End", "calendar:Location", "calendar:IsAllDayEvent",
                                                            "calendar:LegacyFreeBusyStatus", "calendar:Organizer", "calendar:CalendarItemType", "calendar:IsCancelled")),
                            a=quoteattr(start_utc), b=quoteattr(end_utc), n=limit))
        root = child(msg, "RootFolder")
        items = child(root, "Items") if root is not None else None
        events = []
        for m in (items if items is not None else []):
            iid = child(m, "ItemId")
            events.append({"id": iid.get("Id") if iid is not None else None, "subject": text(m, "Subject"), "start": text(m, "Start"), "end": text(m, "End"),
                           "location": text(m, "Location"), "allDay": text(m, "IsAllDayEvent") == "true", "showAs": text(m, "LegacyFreeBusyStatus"),
                           "organizer": mailbox_dict(child(m, "Organizer")), "type": text(m, "CalendarItemType"), "cancelled": text(m, "IsCancelled") == "true"})
        return events

    def create_event(self, subject, start_utc, end_utc, location="", body="", attendees=(), show_as="Busy"):
        """Create a calendar entry WITHOUT sending any invitation (attendees are listed on it but not notified)."""
        attendee_xml = ""
        if attendees:
            attendee_xml = "<t:RequiredAttendees>{0}</t:RequiredAttendees>".format("".join("<t:Attendee>{0}</t:Attendee>".format(mailbox(a)) for a in attendees))
        msg = self.call('<m:CreateItem SendMeetingInvitations="SendToNone"><m:SavedItemFolderId><t:DistinguishedFolderId Id="calendar"/></m:SavedItemFolderId>'
                        '<m:Items><t:CalendarItem><t:Subject>{s}</t:Subject>{b}<t:Start>{a}</t:Start><t:End>{e}</t:End><t:IsAllDayEvent>false</t:IsAllDayEvent>'
                        '<t:LegacyFreeBusyStatus>{f}</t:LegacyFreeBusyStatus>{l}{att}</t:CalendarItem></m:Items></m:CreateItem>'.format(
                            s=escape(subject), b='<t:Body BodyType="Text">{0}</t:Body>'.format(escape(body)) if body else "", a=start_utc, e=end_utc, f=show_as,
                            l="<t:Location>{0}</t:Location>".format(escape(location)) if location else "", att=attendee_xml), idempotent=False)
        return self._created(msg)

    # -- calendar sync and detail (used by the CalDAV endpoint) ----------------------------------------------------------------------------------

    def sync_calendar(self, state=None):
        """Changes in the calendar folder since `state` (None: everything). Returns
        {'state': new state, 'items': [index entries created or updated], 'deleted': [item ids]}; EwsError code ErrorInvalidSyncStateData for a bad state."""
        items, deleted = [], []
        shape = "<m:ItemShape><t:BaseShape>IdOnly</t:BaseShape><t:AdditionalProperties>{0}</t:AdditionalProperties></m:ItemShape>".format("".join(field(u) for u in INDEX_PROPS))
        while True:
            msg = self.call("<m:SyncFolderItems>{shape}<m:SyncFolderId><t:DistinguishedFolderId Id=\"calendar\"/></m:SyncFolderId>{st}<m:MaxChangesReturned>512</m:MaxChangesReturned></m:SyncFolderItems>".format(
                shape=shape, st="<m:SyncState>{0}</m:SyncState>".format(escape(state)) if state else ""))
            state = text(msg, "SyncState")
            changes = child(msg, "Changes")
            for ch in (changes if changes is not None else []):
                kind = _local(ch.tag)
                if kind in ("Create", "Update"):
                    for it in ch:
                        if _local(it.tag) == "CalendarItem":
                            iid = child(it, "ItemId")
                            last = child(it, "LastOccurrence")
                            items.append({"id": iid.get("Id"), "changekey": iid.get("ChangeKey"), "uid": text(it, "UID"), "start": text(it, "Start"), "end": text(it, "End"),
                                          "all_day": text(it, "IsAllDayEvent") == "true", "type": text(it, "CalendarItemType"), "recurring": text(it, "CalendarItemType") == "RecurringMaster",
                                          "last_end": text(last, "End") if last is not None else ""})
                elif kind == "Delete":
                    iid = child(ch, "ItemId")
                    if iid is not None:
                        deleted.append(iid.get("Id"))
            if text(msg, "IncludesLastItemInRange") == "true":
                break
        return {"state": state, "items": items, "deleted": deleted}

    def get_calendar_items(self, item_ids):
        """Full details for calendar items (batched): a list in the order of item_ids, each a dict from parse_calendar_item or an EwsError."""
        out = []
        for i in range(0, len(item_ids), MAX_BATCH):
            batch = item_ids[i:i + MAX_BATCH]
            props = "".join(field(u) for u in DETAIL_PROPS)
            msgs = self.call_multi('<m:GetItem><m:ItemShape><t:BaseShape>IdOnly</t:BaseShape><t:BodyType>Text</t:BodyType><t:AdditionalProperties>{0}</t:AdditionalProperties></m:ItemShape>'
                                   '<m:ItemIds>{1}</m:ItemIds></m:GetItem>'.format(props, "".join("<t:ItemId Id={0}/>".format(quoteattr(x)) for x in batch)))
            if len(msgs) != len(batch):
                raise EwsError("Exchange answered {0} results for {1} items".format(len(msgs), len(batch)))
            for m in msgs:
                if isinstance(m, EwsError):
                    out.append(m)
                    continue
                items = child(m, "Items")
                cal = [c for c in items if _local(c.tag) == "CalendarItem"] if items is not None else []
                out.append(parse_calendar_item(cal[0]) if cal else EwsError("not a calendar item", "NotCalendarItem"))
        return out

    # -- calendar writes (profile "caldav" only) ---------------------------------------------------------------------------------------------------

    def create_calendar_item(self, ev):
        """Create a calendar item from a calconv.Event, without notifying anybody. Returns {'id', 'changekey'}."""
        msg = self.call('<m:CreateItem SendMeetingInvitations="SendToNone"><m:SavedItemFolderId><t:DistinguishedFolderId Id="calendar"/></m:SavedItemFolderId>'
                        '<m:Items>{0}</m:Items></m:CreateItem>'.format(calendar_item_xml(ev)), idempotent=False)
        made = self._created(msg)
        return {"id": made["id"], "changekey": made["changeKey"]}

    def update_calendar_item(self, item_id, changekey, ev, with_recurrence=True, with_attendees=True):
        """Replace the content of a calendar item with the Event's. Returns the new {'id', 'changekey'}. A stale changekey is answered by Exchange as ErrorIrresolvableConflict."""
        sets = "".join(calendar_set_fields(ev, with_recurrence, with_attendees))
        msg = self.call('<m:UpdateItem ConflictResolution="NeverOverwrite" SendMeetingInvitationsOrCancellations="SendToNone"><m:ItemChanges><t:ItemChange>'
                        '<t:ItemId Id={i} ChangeKey={c}/><t:Updates>{u}</t:Updates></t:ItemChange></m:ItemChanges></m:UpdateItem>'.format(
                            i=quoteattr(item_id), c=quoteattr(changekey), u=sets), idempotent=False)
        items = child(msg, "Items")
        for m in (items if items is not None else []):
            iid = child(m, "ItemId")
            if iid is not None:
                return {"id": iid.get("Id"), "changekey": iid.get("ChangeKey")}
        return {"id": item_id, "changekey": changekey}

    def delete_calendar_item(self, item_id):
        """Move a calendar item (or one occurrence) to Deleted Items, without notifying anybody."""
        self.call('<m:DeleteItem DeleteType="MoveToDeletedItems" SendMeetingCancellations="SendToNone"><m:ItemIds><t:ItemId Id={0}/></m:ItemIds></m:DeleteItem>'.format(quoteattr(item_id)),
                  idempotent=False)

    def find_occurrence(self, master_id, original_start_utc):
        """The ItemId of one occurrence of a series (found through a calendar view around its original start), or None."""
        import datetime
        from . import timeutil
        center = timeutil.parse_utc(original_start_utc)
        msg = self.call('<m:FindItem Traversal="Shallow"><m:ItemShape><t:BaseShape>IdOnly</t:BaseShape><t:AdditionalProperties>{props}</t:AdditionalProperties></m:ItemShape>'
                        '<m:CalendarView StartDate={a} EndDate={b} MaxEntriesReturned="200"/><m:ParentFolderIds><t:DistinguishedFolderId Id="calendar"/></m:ParentFolderIds></m:FindItem>'.format(
                            props="".join(field(u) for u in ("calendar:OriginalStart", "calendar:Start", "calendar:CalendarItemType", "calendar:UID")),
                            a=quoteattr(timeutil.iso_z(center - datetime.timedelta(days=1))), b=quoteattr(timeutil.iso_z(center + datetime.timedelta(days=2)))))
        root = child(msg, "RootFolder")
        items = child(root, "Items") if root is not None else None
        for m in (items if items is not None else []):
            if text(m, "OriginalStart") == original_start_utc or (not text(m, "OriginalStart") and text(m, "Start") == original_start_utc):
                if text(m, "CalendarItemType") in ("Occurrence", "Exception"):
                    iid = child(m, "ItemId")
                    return {"id": iid.get("Id"), "changekey": iid.get("ChangeKey"), "uid": text(m, "UID")}
        return None

# SPDX-License-Identifier: GPL-2.0-or-later
"""CalDAV (RFC 4791, the subset real clients use) on top of Exchange Web Services.

handle(Request, Server) -> Response is a plain function over bytes: no sockets, no environment, so it is tested without a web server.
The URL space is fixed and small:

  /                                  entry point (current-user-principal)
  /principals/me/                    the user (calendar-home-set)
  /calendars/me/                     calendar home
  /calendars/me/calendar/            THE calendar (the user's default Exchange calendar)
  /calendars/me/calendar/<uid>.ics   one event or series

Supported: OPTIONS, PROPFIND (Depth 0/1), REPORT calendar-query (component and time-range filters) and calendar-multiget, GET, HEAD,
PUT (create and change, If-Match / If-None-Match honoured), DELETE (into Deleted Items). Not supported, and answered clearly: sync-collection,
MKCALENDAR, PROPPATCH, MOVE/COPY, other calendars, to-dos, free-busy, scheduling. Nobody is ever notified: attendees of a meeting are not
informed of changes made here, a meeting organised by somebody else keeps its attendee list when edited here.

Python-3.5-safe: no f-strings.
"""
import sys
if __name__ == "__main__":
    sys.exit("ewsmcp.caldav is a library module, not a standalone script")

import datetime
import re
import urllib.parse
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape

from . import calconv, ews, ical, timeutil
from .filelock import FileLock, LockTimeout

D, C, CS = "DAV:", "urn:ietf:params:xml:ns:caldav", "http://calendarserver.org/ns/"
ROOT, PRINCIPAL, HOME, CAL = "/", "/principals/me/", "/calendars/me/", "/calendars/me/calendar/"
ALLOW = "OPTIONS, GET, HEAD, PUT, DELETE, PROPFIND, REPORT"
MAX_BODY = 2 * 1024 * 1024
FAR = datetime.datetime(9999, 12, 31)


class Request(object):
    def __init__(self, method, path, headers=None, body=b""):
        self.method, self.headers, self.body = method.upper(), dict((k.lower(), v) for k, v in (headers or {}).items()), body
        self.path = "/" + path.lstrip("/") if path else "/"


class Response(object):
    def __init__(self, status, body=b"", headers=None, content_type="text/plain; charset=utf-8"):
        self.status = status
        self.body = body.encode("utf-8") if isinstance(body, str) else body
        self.headers = list(headers or [])
        if body:
            self.headers.append(("Content-Type", content_type))


class Server(object):
    """What handle() needs: the Exchange client (profile caldav), the Index, the URL prefix of the script, and the zone for floating times."""

    def __init__(self, client, index, prefix="", default_zone=None, lock_path=None):
        self.client, self.index, self.prefix, self.default_zone = client, index, prefix.rstrip("/"), default_zone
        self.write_lock = FileLock(lock_path, timeout=20.0, stale=120.0) if lock_path else None


def href(server, path):
    return urllib.parse.quote(server.prefix + path, safe="/@=+~.-_,")


def plain(status, text):
    return Response(status, text + "\n")


def error_xml(status, inner, message=""):
    body = '<?xml version="1.0" encoding="utf-8"?><d:error xmlns:d="DAV:" xmlns:c="{0}">{1}</d:error>'.format(C, inner)
    return Response(status, body, content_type="application/xml; charset=utf-8")


def etag(entry):
    return '"{0}"'.format(entry["changekey"])


def etag_matches(header, entry):
    if header is None:
        return True
    for tag in re.split(r",\s*", header.strip()):
        tag = tag.strip()
        if tag == "*" or tag.lstrip("W/").strip('"') == entry["changekey"]:
            return True
    return False


# -- dispatch -------------------------------------------------------------------------------------------------------------------------------------

def handle(req, server):
    try:
        return _handle(req, server)
    except ews.AuthError as e:
        return plain(502, "Exchange refused the login: {0}".format(e))
    except ews.Unreachable as e:
        return plain(502, "Exchange is not reachable: {0}".format(e))
    except ews.Refused as e:
        return plain(500, "internal safety check: {0}".format(e))
    except ews.EwsError as e:
        code = getattr(e, "code", None)
        if code in ("ErrorIrresolvableConflict", "ErrorChangeKeyRequiredForWriteOperations"):
            return plain(412, "the event was changed meanwhile")
        if code == "ErrorItemNotFound":
            return plain(404, "no such event")
        return plain(502, "Exchange answered: {0}".format(e))
    except LockTimeout:
        return plain(503, "busy, try again")


def _handle(req, server):
    path = req.path
    if len(req.body) > MAX_BODY:
        return plain(413, "request too large")
    if req.method == "OPTIONS":
        return Response(200, b"", [("DAV", "1, calendar-access"), ("Allow", ALLOW)])
    if path.startswith(CAL) and path != CAL and not path.endswith("/"):
        name = path[len(CAL):]
        if "/" in name:
            return plain(404, "not found")
        if req.method in ("GET", "HEAD"):
            return get(req, server, name)
        if req.method == "PUT":
            return put(req, server, name)
        if req.method == "DELETE":
            return delete(req, server, name)
        if req.method == "PROPFIND":
            return propfind(req, server)
        if req.method == "REPORT":
            return report(req, server)
        return plain(405, "method not allowed")
    if path.rstrip("/") + "/" not in (ROOT, PRINCIPAL, HOME, CAL):
        return plain(404, "not found")
    if not path.endswith("/"):
        return Response(301, b"", [("Location", href(server, path + "/"))])
    if req.method == "PROPFIND":
        return propfind(req, server)
    if req.method == "REPORT" and path == CAL:
        return report(req, server)
    if req.method in ("GET", "HEAD"):
        return Response(200, "ews-mcp-cgi CalDAV endpoint\n" if req.method == "GET" else b"")
    if req.method in ("MKCALENDAR", "MKCOL", "PROPPATCH", "MOVE", "COPY", "DELETE", "PUT"):
        return plain(403, "this endpoint serves one fixed calendar and cannot be changed this way")
    return plain(405, "method not allowed")


# -- XML ----------------------------------------------------------------------------------------------------------------------------------------------

def parse_xml(body):
    if not body.strip():
        return None
    if b"<!DOCTYPE" in body[:4000] or b"<!ENTITY" in body[:4000]:
        raise ValueError("DTDs are not accepted")
    return ET.fromstring(body)


def qn(tag):
    return tag[1:].split("}", 1) if tag.startswith("{") else ("", tag)


def requested_props(root):
    """List of '{ns}name' from <prop>; None means all known."""
    if root is None:
        return None
    prop = next((c for c in root if c.tag == "{DAV:}prop"), None)
    if prop is None:
        return None
    return [c.tag for c in prop]


def multistatus(parts):
    xml = ('<?xml version="1.0" encoding="utf-8"?><d:multistatus xmlns:d="DAV:" xmlns:c="{c}" xmlns:cs="{cs}">{p}</d:multistatus>').format(c=C, cs=CS, p="".join(parts))
    return Response(207, xml, content_type="application/xml; charset=utf-8")


PREFIX = {D: "d", C: "c", CS: "cs"}


def tag_name(full):
    ns, local = qn(full)
    return "{0}:{1}".format(PREFIX[ns], local) if ns in PREFIX else None


def node_xml(full, inner=""):
    t = tag_name(full)
    if t is None:
        ns, local = qn(full)
        return '<x:{0} xmlns:x="{1}"/>'.format(re.sub(r"[^A-Za-z0-9_.-]", "_", local), escape(ns, {'"': "&quot;"}))
    return "<{0}>{1}</{0}>".format(t, inner) if inner else "<{0}/>".format(t)


def response_xml(server, path, known, wanted, is_event=False):
    """<d:response> with propstat 200 for known props and 404 for the rest. `known` maps '{ns}name' to inner xml."""
    names = list(known) if wanted is None else wanted
    ok = "".join(node_xml(n, known[n]) for n in names if n in known)
    missing = "".join(node_xml(n) for n in names if n not in known)
    stats = ""
    if ok or not missing:
        stats += "<d:propstat><d:prop>{0}</d:prop><d:status>HTTP/1.1 200 OK</d:status></d:propstat>".format(ok)
    if missing:
        stats += "<d:propstat><d:prop>{0}</d:prop><d:status>HTTP/1.1 404 Not Found</d:status></d:propstat>".format(missing)
    return "<d:response><d:href>{0}</d:href>{1}</d:response>".format(escape(href(server, path)), stats)


def collection_props(server, path):
    d = lambda n: "{" + D + "}" + n   # noqa: E731
    c = lambda n: "{" + C + "}" + n   # noqa: E731
    cs = lambda n: "{" + CS + "}" + n  # noqa: E731
    h = lambda p: "<d:href>{0}</d:href>".format(escape(href(server, p)))  # noqa: E731
    props = {
        d("resourcetype"): "<d:collection/>",
        d("current-user-principal"): h(PRINCIPAL),
        d("owner"): h(PRINCIPAL),
        d("principal-URL"): h(PRINCIPAL),
        d("current-user-privilege-set"): "<d:privilege><d:read/></d:privilege><d:privilege><d:write/></d:privilege>",
        d("supported-report-set"): "<d:supported-report><d:report><c:calendar-query/></d:report></d:supported-report><d:supported-report><d:report><c:calendar-multiget/></d:report></d:supported-report>",
    }
    if path == ROOT:
        props[d("displayname")] = "ews-mcp-cgi"
    elif path == PRINCIPAL:
        props[d("resourcetype")] = "<d:collection/><d:principal/>"
        props[d("displayname")] = "me"
        props[c("calendar-home-set")] = h(HOME)
    elif path == HOME:
        props[d("displayname")] = "calendars"
    elif path == CAL:
        props[d("resourcetype")] = "<d:collection/><c:calendar/>"
        props[d("displayname")] = "Exchange calendar"
        props[cs("getctag")] = escape(server.index.ctag())
        props[c("supported-calendar-component-set")] = '<c:comp name="VEVENT"/>'
        props[c("calendar-description")] = "Exchange calendar"
    return props


def event_props(entry, text=None):
    props = {"{DAV:}resourcetype": "", "{DAV:}getetag": escape(etag(entry)), "{DAV:}getcontenttype": "text/calendar; charset=utf-8; component=VEVENT"}
    if text is not None:
        props["{" + D + "}getcontentlength"] = str(len(text.encode("utf-8")))
        props["{" + C + "}calendar-data"] = escape(text)
    return props


# -- methods ---------------------------------------------------------------------------------------------------------------------------------------------

def propfind(req, server):
    try:
        root = parse_xml(req.body)
    except (ValueError, ET.ParseError) as e:
        return plain(400, "bad XML: {0}".format(e))
    wanted = requested_props(root)
    depth = req.headers.get("depth", "1")
    path = req.path
    parts = []
    if path.startswith(CAL) and path != CAL:
        server.index.refresh()
        entry = server.index.find(path[len(CAL):])
        if entry is None:
            return plain(404, "no such event")
        need_data = wanted is not None and "{" + C + "}calendar-data" in wanted
        text = server.index.texts([entry]).get(entry["name"]) if need_data else None
        return multistatus([response_xml(server, path, event_props(entry, text), wanted, True)])
    if path.rstrip("/") + "/" in (ROOT, PRINCIPAL, HOME, CAL):
        path = path.rstrip("/") + "/"
        if path == CAL:
            server.index.refresh()
    else:
        return plain(404, "not found")
    parts.append(response_xml(server, path, collection_props(server, path), wanted))
    if depth != "0":
        if path == ROOT:
            parts.append(response_xml(server, PRINCIPAL, collection_props(server, PRINCIPAL), wanted))
            parts.append(response_xml(server, HOME, collection_props(server, HOME), wanted))
        elif path == PRINCIPAL:
            parts.append(response_xml(server, HOME, collection_props(server, HOME), wanted))
        elif path == HOME:
            server.index.refresh()
            parts.append(response_xml(server, CAL, collection_props(server, CAL), wanted))
        elif path == CAL:
            entries = server.index.entries()
            need_data = wanted is not None and "{" + C + "}calendar-data" in wanted
            texts = server.index.texts(entries) if need_data else {}
            for e in entries:
                parts.append(response_xml(server, CAL + e["name"], event_props(e, texts.get(e["name"])), wanted, True))
    return multistatus(parts)


def _time_range(root):
    """(start, end) naive UTC datetimes of a calendar-query time-range filter, or (None, None)."""
    for el in root.iter("{" + C + "}time-range"):
        def conv(v):
            try:
                return datetime.datetime.strptime(v, "%Y%m%dT%H%M%SZ") if v else None
            except ValueError:
                return None
        return conv(el.get("start")), conv(el.get("end"))
    return None, None


def _in_range(entry, start, end):
    if start is None and end is None:
        return True
    try:
        s = timeutil.parse_utc(entry["start"])
        e = timeutil.parse_utc(entry["end"])
        if entry.get("recurring"):
            e = timeutil.parse_utc(entry["last_end"]) if entry.get("last_end") else FAR
    except (ValueError, KeyError, TypeError):
        return True
    return (end is None or s < end) and (start is None or e > start)


def report(req, server):
    try:
        root = parse_xml(req.body)
    except (ValueError, ET.ParseError) as e:
        return plain(400, "bad XML: {0}".format(e))
    if root is None:
        return plain(400, "a REPORT needs a body")
    kind = root.tag
    wanted = requested_props(root)
    need_data = wanted is not None and "{" + C + "}calendar-data" in wanted
    server.index.refresh()
    if kind == "{" + C + "}calendar-query":
        for comp in root.iter("{" + C + "}comp-filter"):
            if comp.get("name") not in ("VCALENDAR", "VEVENT"):
                return error_xml(403, "<c:supported-filter/>")
        start, end = _time_range(root)
        entries = [e for e in server.index.entries() if _in_range(e, start, end)]
        names = None
    elif kind == "{" + C + "}calendar-multiget":
        wanted_names = []
        for h in root.iter("{DAV:}href"):
            p = urllib.parse.unquote((h.text or "").strip())
            if server.prefix and p.startswith(server.prefix):
                p = p[len(server.prefix):]
            wanted_names.append(p)
        by_name = dict((e["name"], e) for e in server.index.entries())
        entries = [by_name[p[len(CAL):]] for p in wanted_names if p.startswith(CAL) and p[len(CAL):] in by_name]
        names = wanted_names
    else:
        return error_xml(403, "<d:supported-report/>")
    texts = server.index.texts(entries) if need_data else {}
    parts = [response_xml(server, CAL + e["name"], event_props(e, texts.get(e["name"])), wanted, True) for e in entries if not need_data or e["name"] in texts]
    if names is not None:
        have = set(CAL + e["name"] for e in entries)
        for p in names:
            if p not in have:
                parts.append("<d:response><d:href>{0}</d:href><d:status>HTTP/1.1 404 Not Found</d:status></d:response>".format(escape(href(server, p))))
    return multistatus(parts)


def get(req, server, name):
    server.index.refresh()
    entry = server.index.find(name)
    if entry is None:
        return plain(404, "no such event")
    text = server.index.texts([entry]).get(name)
    if text is None:
        return plain(502, "Exchange could not give this event")
    body = text.encode("utf-8")
    return Response(200, b"" if req.method == "HEAD" else body, [("ETag", etag(entry)), ("Content-Length", str(len(body)))], "text/calendar; charset=utf-8")


def _same(a, b):
    return (a.start, a.end, a.all_day, a.summary, a.location, a.description, a.free_busy, a.sensitivity, a.reminder_minutes) == \
           (b.start, b.end, b.all_day, b.summary, b.location, b.description, b.free_busy, b.sensitivity, b.reminder_minutes)


def _model_of(item, server):
    """The calconv.Event for an Exchange item (via its own iCalendar text), for comparisons."""
    return calconv.parse_event(calconv.calendar_text(item, [], item.get("uid") or "x"), server.default_zone)


def _apply_occurrences(server, master_id, ev):
    """Make the series' exceptions and removed occurrences match the Event (the master itself is already written)."""
    if not ev.recurrence or not (ev.overrides or ev.excluded):
        return
    master = server.client.get_calendar_items([master_id])[0]
    if isinstance(master, ews.EwsError):
        raise master
    exc_items = [x for x in server.client.get_calendar_items([m["id"] for m in master["modified"] if m.get("id")]) if not isinstance(x, ews.EwsError)] if master["modified"] else []
    existing = dict((timeutil.parse_utc(x["original_start"]), x) for x in exc_items if x.get("original_start"))
    gone = set(timeutil.parse_utc(x) for x in master["deleted"] if x)
    for ov in ev.overrides:
        prior = existing.get(ov.recurrence_id)
        if prior is not None:
            try:
                if _same(_model_of(prior, server), ov):
                    continue
            except calconv.Unsupported:
                pass
        occ = server.client.find_occurrence(master_id, timeutil.iso_z(ov.recurrence_id))
        if occ is None:
            raise ews.EwsError("an exception refers to {0}, which is no occurrence of this series".format(ov.recurrence_id))
        server.client.update_calendar_item(occ["id"], occ["changekey"], ov, with_recurrence=False, with_attendees=False)
    for ex in ev.excluded:
        if ex in gone or (ex in existing and existing[ex].get("is_cancelled")):
            continue
        if any(o.recurrence_id == ex for o in ev.overrides):
            continue
        occ = server.client.find_occurrence(master_id, timeutil.iso_z(ex))
        if occ is not None:
            server.client.delete_calendar_item(occ["id"])


def put(req, server, name):
    try:
        text = req.body.decode("utf-8")
    except UnicodeDecodeError:
        return plain(400, "the event must be UTF-8")
    try:
        ev = calconv.parse_event(text, server.default_zone)
    except ical.ICalError as e:
        return plain(400, "not valid iCalendar: {0}".format(e))
    except calconv.Unsupported as e:
        return plain(403, "cannot be stored in Exchange: {0}".format(e))
    if server.write_lock:
        server.write_lock.acquire()
    try:
        server.index.refresh()
        entry = server.index.find(name)
        if_match, if_none = req.headers.get("if-match"), req.headers.get("if-none-match")
        if entry is None:
            if if_match is not None and if_match.strip() != "*":
                return plain(412, "no such event")
            clash = server.index.find_uid(ev.uid)
            if clash is not None:
                return error_xml(409, '<c:no-uid-conflict><d:href>{0}</d:href></c:no-uid-conflict>'.format(escape(href(server, CAL + clash["name"]))))
            made = server.client.create_calendar_item(ev)
            _apply_occurrences(server, made["id"], ev)
            created = True
        else:
            if if_none is not None and if_none.strip() == "*":
                return plain(412, "the event already exists")
            if not etag_matches(if_match, entry):
                return plain(412, "the event was changed meanwhile")
            current = server.client.get_calendar_items([entry["id"]])[0]
            if isinstance(current, ews.EwsError):
                raise current
            if current["changekey"] != entry["changekey"]:
                return plain(412, "the event was changed meanwhile")
            server.client.update_calendar_item(entry["id"], entry["changekey"], ev, with_recurrence=True, with_attendees=not current["is_meeting"])
            _apply_occurrences(server, entry["id"], ev)
            created = False
        server.index.refresh()
        fresh = server.index.find_uid(ev.uid) if created else server.index.find(name)
    finally:
        if server.write_lock:
            server.write_lock.release()
    headers = [("ETag", etag(fresh))] if fresh else []
    if created and fresh and fresh["name"] != name:
        headers.append(("Content-Location", href(server, CAL + fresh["name"])))
    return Response(201 if created else 204, b"", headers)


def delete(req, server, name):
    if server.write_lock:
        server.write_lock.acquire()
    try:
        server.index.refresh()
        entry = server.index.find(name)
        if entry is None:
            return plain(404, "no such event")
        if not etag_matches(req.headers.get("if-match"), entry):
            return plain(412, "the event was changed meanwhile")
        server.client.delete_calendar_item(entry["id"])
        server.index.refresh()
    finally:
        if server.write_lock:
            server.write_lock.release()
    return Response(204)

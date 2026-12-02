# SPDX-License-Identifier: GPL-2.0-or-later
"""iCalendar (RFC 5545), as much as a calendar bridge needs: parse and write components, values, durations and recurrence rules.

  parse(text)        -> Component tree (VCALENDAR with VEVENT, VTIMEZONE, VALARM ... children); ICalError for text that is not iCalendar
  component.text()   -> the text, CRLF line ends, folded at 75 octets
  Value              a DATE / DATE-TIME property value: kind "date", "utc", "zoned" (with tzid) or "floating"
  parse_rrule / format_rrule, parse_duration / format_duration

Python-3.5-safe: no f-strings.
"""
import sys
if __name__ == "__main__":
    sys.exit("ewsmcp.ical is a library module, not a standalone script")

import datetime
import re


class ICalError(ValueError):
    pass


class Prop(object):
    def __init__(self, name, value, params=None):
        self.name, self.value, self.params = name.upper(), value, dict((k.upper(), v) for k, v in (params or {}).items())

    def __repr__(self):
        return "Prop({0!r}, {1!r}, {2!r})".format(self.name, self.value, self.params)

    def param(self, name, default=None):
        return self.params.get(name.upper(), default)


class Component(object):
    def __init__(self, name, props=None, children=None):
        self.name, self.props, self.children = name.upper(), list(props or []), list(children or [])

    def __repr__(self):
        return "Component({0!r}, {1} props, {2} children)".format(self.name, len(self.props), len(self.children))

    def get(self, name):
        name = name.upper()
        return next((p for p in self.props if p.name == name), None)

    def value(self, name, default=None):
        p = self.get(name)
        return p.value if p is not None else default

    def all(self, name):
        name = name.upper()
        return [p for p in self.props if p.name == name]

    def components(self, name):
        name = name.upper()
        return [c for c in self.children if c.name == name]

    def add(self, name, value, **params):
        self.props.append(Prop(name, value, params))
        return self

    def text(self):
        out = []
        self._lines(out)
        return "".join(fold(line) + "\r\n" for line in out)

    def _lines(self, out):
        out.append("BEGIN:" + self.name)
        for p in self.props:
            out.append(format_property(p))
        for c in self.children:
            c._lines(out)
        out.append("END:" + self.name)


# -- text, folding, escaping ------------------------------------------------------------------------------------------------------------

def escape_text(s):
    return s.replace("\\", "\\\\").replace(";", "\;").replace(",", "\\,").replace("\r\n", "\\n").replace("\n", "\\n").replace("\r", "\\n")


def unescape_text(s):
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            n = s[i + 1]
            out.append("\n" if n in "nN" else n)
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def fold(line):
    """Fold at 75 octets without splitting a UTF-8 character; continuation lines start with one space."""
    if len(line.encode("utf-8")) <= 75:
        return line
    out, current, size = [], "", 0
    limit = 75
    for ch in line:
        n = len(ch.encode("utf-8"))
        if size + n > limit:
            out.append(current)
            current, size, limit = "", 0, 74            # the leading space of a continuation line takes one octet
        current += ch
        size += n
    out.append(current)
    return "\r\n ".join(out)


def unfold(text):
    lines = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        elif raw != "":
            lines.append(raw)
    return lines


def format_property(p):
    out = p.name
    for k in sorted(p.params):
        v = p.params[k]
        if re.search(r'[;:,"]', v):
            v = '"' + v.replace('"', "'") + '"'
        out += ";{0}={1}".format(k, v)
    return out + ":" + p.value


def _parse_line(line):
    i, n = 0, len(line)
    while i < n and line[i] not in ";:":
        i += 1
    name = line[:i]
    if not name or not re.match(r"^[A-Za-z0-9-]+$", name):
        raise ICalError("not a content line: {0!r}".format(line[:60]))
    params = {}
    while i < n and line[i] == ";":
        i += 1
        j = i
        while j < n and line[j] not in "=;:":
            j += 1
        pname = line[i:j]
        if j >= n or line[j] != "=":
            raise ICalError("bad parameter in {0!r}".format(line[:60]))
        j += 1
        values = []
        while True:
            if j < n and line[j] == '"':
                k = line.find('"', j + 1)
                if k < 0:
                    raise ICalError("unterminated quote in {0!r}".format(line[:60]))
                values.append(line[j + 1:k])
                j = k + 1
            else:
                k = j
                while k < n and line[k] not in ",;:":
                    k += 1
                values.append(line[j:k])
                j = k
            if j < n and line[j] == ",":
                j += 1
                continue
            break
        params[pname.upper()] = ",".join(values)
        i = j
    if i >= n or line[i] != ":":
        raise ICalError("missing value in {0!r}".format(line[:60]))
    return Prop(name, line[i + 1:], params)


def parse(text):
    """The first top-level component of an iCalendar text."""
    stack, root = [], None
    for line in unfold(text):
        upper = line.upper()
        if upper.startswith("BEGIN:"):
            comp = Component(line[6:].strip())
            if stack:
                stack[-1].children.append(comp)
            elif root is None:
                root = comp
            else:
                raise ICalError("more than one top-level component")
            stack.append(comp)
        elif upper.startswith("END:"):
            if not stack or stack[-1].name != line[4:].strip().upper():
                raise ICalError("END:{0} does not match".format(line[4:].strip()))
            stack.pop()
        else:
            if not stack:
                raise ICalError("content outside a component: {0!r}".format(line[:60]))
            stack[-1].props.append(_parse_line(line))
    if root is None or stack:
        raise ICalError("not an iCalendar object (no complete BEGIN/END)")
    return root


# -- values -------------------------------------------------------------------------------------------------------------------------------

class Value(object):
    """A DATE or DATE-TIME value. kind: "date" (dt is a datetime.date), "utc", "zoned" (naive local dt + tzid) or "floating"."""

    def __init__(self, kind, dt, tzid=None):
        self.kind, self.dt, self.tzid = kind, dt, tzid

    def __eq__(self, other):
        return isinstance(other, Value) and (self.kind, self.dt, self.tzid) == (other.kind, other.dt, other.tzid)

    def __repr__(self):
        return "Value({0!r}, {1!r}, {2!r})".format(self.kind, self.dt, self.tzid)


_DATE = re.compile(r"^(\d{4})(\d\d)(\d\d)$")
_DATETIME = re.compile(r"^(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)(Z?)$")


def parse_value(text, tzid=None, is_date=False):
    text = text.strip()
    m = _DATE.match(text)
    if m:
        try:
            return Value("date", datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3))))
        except ValueError:
            raise ICalError("bad date {0!r}".format(text))
    m = _DATETIME.match(text)
    if not m:
        raise ICalError("bad date-time {0!r}".format(text))
    try:
        dt = datetime.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5)), min(int(m.group(6)), 59))
    except ValueError:
        raise ICalError("bad date-time {0!r}".format(text))
    if m.group(7):
        return Value("utc", dt)
    if tzid:
        return Value("zoned", dt, tzid)
    return Value("floating", dt)


def prop_value(prop):
    """The Value of a DTSTART / DTEND / RECURRENCE-ID / EXDATE property (first value of a list)."""
    first = prop.value.split(",")[0]
    if prop.param("VALUE", "").upper() == "DATE":
        v = parse_value(first)
        if v.kind != "date":
            raise ICalError("VALUE=DATE with a date-time")
        return v
    return parse_value(first, prop.param("TZID"))


def prop_values(prop):
    """All values of a property that may carry a list (EXDATE, RDATE)."""
    return [prop_value(Prop(prop.name, part, prop.params)) for part in prop.value.split(",") if part]


def format_value(v):
    """(text, params) for a Value: params carry VALUE=DATE or TZID as needed."""
    if v.kind == "date":
        return v.dt.strftime("%Y%m%d"), {"VALUE": "DATE"}
    text = v.dt.strftime("%Y%m%dT%H%M%S")
    if v.kind == "utc":
        return text + "Z", {}
    if v.kind == "zoned":
        return text, {"TZID": v.tzid}
    return text, {}


def parse_duration(text):
    m = re.match(r"^([+-]?)P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?$", text.strip())
    if not m or text.strip() in ("P", "-P", "+P", "PT", "-PT", "+PT"):
        raise ICalError("bad duration {0!r}".format(text))
    sign = -1 if m.group(1) == "-" else 1
    weeks, days, hours, minutes, seconds = [int(x or 0) for x in m.groups()[1:]]
    return sign * datetime.timedelta(weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds)


def format_duration(td):
    seconds = int(td.total_seconds())
    sign = "-" if seconds < 0 else ""
    seconds = abs(seconds)
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    out = sign + "P"
    if days:
        out += "{0}D".format(days)
    if hours or minutes or secs or not days:
        out += "T"
        if hours:
            out += "{0}H".format(hours)
        if minutes:
            out += "{0}M".format(minutes)
        if secs or not (hours or minutes):
            out += "{0}S".format(secs)
    return out


# -- recurrence rules ---------------------------------------------------------------------------------------------------------------------------

_WEEKDAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
_KNOWN_RULE_PARTS = ("FREQ", "INTERVAL", "COUNT", "UNTIL", "BYDAY", "BYMONTHDAY", "BYMONTH", "BYSETPOS", "WKST")


def parse_rrule(text):
    """{'FREQ': 'WEEKLY', 'INTERVAL': 2, 'BYDAY': ['FR'], 'UNTIL': Value, ...}; ICalError for rules this bridge cannot represent."""
    rule = {}
    for part in text.strip().split(";"):
        if not part:
            continue
        if "=" not in part:
            raise ICalError("bad RRULE {0!r}".format(text))
        k, v = part.split("=", 1)
        k = k.upper()
        if k not in _KNOWN_RULE_PARTS:
            raise ICalError("unsupported RRULE part {0}".format(k))
        if k == "FREQ":
            if v.upper() not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
                raise ICalError("unsupported FREQ {0}".format(v))
            rule[k] = v.upper()
        elif k in ("INTERVAL", "COUNT"):
            if not v.isdigit() or int(v) < 1:
                raise ICalError("bad {0}".format(k))
            rule[k] = int(v)
        elif k == "UNTIL":
            rule[k] = parse_value(v)
        elif k == "BYDAY":
            days = []
            for item in v.upper().split(","):
                m = re.match(r"^([+-]?\d{1,2})?(MO|TU|WE|TH|FR|SA|SU)$", item)
                if not m:
                    raise ICalError("bad BYDAY item {0!r}".format(item))
                days.append((int(m.group(1)) if m.group(1) else 0, m.group(2)))
            rule[k] = days
        elif k in ("BYMONTHDAY", "BYMONTH", "BYSETPOS"):
            try:
                rule[k] = [int(x) for x in v.split(",")]
            except ValueError:
                raise ICalError("bad {0}".format(k))
        else:
            if v.upper() not in _WEEKDAYS:
                raise ICalError("bad WKST")
            rule[k] = v.upper()
    if "FREQ" not in rule:
        raise ICalError("RRULE without FREQ")
    if "COUNT" in rule and "UNTIL" in rule:
        raise ICalError("RRULE with both COUNT and UNTIL")
    return rule


def format_rrule(rule):
    parts = ["FREQ=" + rule["FREQ"]]
    if rule.get("INTERVAL", 1) != 1:
        parts.append("INTERVAL={0}".format(rule["INTERVAL"]))
    if "BYDAY" in rule:
        parts.append("BYDAY=" + ",".join(("{0}".format(n) if n else "") + d for n, d in rule["BYDAY"]))
    for k in ("BYMONTHDAY", "BYMONTH", "BYSETPOS"):
        if k in rule:
            parts.append("{0}={1}".format(k, ",".join(str(x) for x in rule[k])))
    if "WKST" in rule:
        parts.append("WKST=" + rule["WKST"])
    if "COUNT" in rule:
        parts.append("COUNT={0}".format(rule["COUNT"]))
    if "UNTIL" in rule:
        parts.append("UNTIL=" + format_value(rule["UNTIL"])[0])
    return ";".join(parts)

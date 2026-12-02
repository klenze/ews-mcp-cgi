#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Try the Exchange login the way the CGI will, step by step, and say where it stops. READ-ONLY.

    python3 scripts/ews_probe.py [--config] [--url URL] [--user NAME] [--domain DOMAIN] [--ca-file PEM] [--calendar] [--read] [--draft] [--event]

Without --config the password is asked for (or taken from the environment variable EWS_PASSWORD); with --config the login
comes from config/ews_credentials as the server will use it. Nothing is written anywhere and nothing is sent: the steps are

  1. TCP and TLS to the server
  2. an unauthenticated request: which login methods does it offer? (some servers offer Basic but refuse it by policy, so NTLM is needed)
  3. the NTLM handshake with your login
  4. GetFolder "inbox": the folder name and message counts          (and, with --calendar, how many entries the next 7 days hold)

More requests, each one a thing the MCP tools do (so each shows whether Exchange accepts our XML):
  --read    FindItem (the newest 3 inbox messages: sender and subject), GetItem (the newest one: size of its text, attachments), and a search by subject
  --draft   WRITES: saves one draft in your Drafts folder, subject "ews_probe test - safe to delete", no recipients, nothing is sent
  --event   WRITES: creates one calendar entry "ews_probe test - safe to delete" tomorrow 03:00-03:15 Berlin time, without invitations
            (delete both by hand afterwards; the script never deletes anything)

The password is never printed. Exit status 0 = every step worked.

Python-3.5-safe: no f-strings.
"""
import os
import sys

if os.environ.get("GATEWAY_INTERFACE"):      # not a CGI script: refuse before doing anything else
    sys.stdout.write("Status: 403 Forbidden\r\nContent-Type: text/plain\r\n\r\nThis is not a CGI script.\n")
    sys.exit(1)

import datetime
import getpass
import http.client
import time
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib"))

from ewsmcp import ews, ntlm, timeutil  # noqa: E402


def say(ok, text):
    print("{0}  {1}".format("ok  " if ok else "FAIL", text))
    return ok


def parse_args(argv):
    opts = {"config": False, "url": None, "user": None, "domain": "", "ca-file": None, "calendar": False, "read": False, "draft": False, "event": False}
    it = iter(argv[1:])
    for a in it:
        if a == "--config":
            opts["config"] = True
        elif a in ("--calendar", "--read", "--draft", "--event"):
            opts[a[2:]] = True
        elif a in ("--url", "--user", "--domain", "--ca-file"):
            try:
                opts[a[2:]] = next(it)
            except StopIteration:
                return None
        else:
            return None
    return opts


def main(argv):
    opts = parse_args(argv)
    if opts is None:
        sys.stderr.write(__doc__)
        return 2
    if opts["config"]:
        try:
            cfg = ews.load_config()
        except ews.ConfigError as e:
            say(False, str(e))
            return 1
    else:
        url = opts["url"] or input("EWS URL (https://host/EWS/Exchange.asmx): ").strip()
        user = opts["user"] or input("user name (as you type it into Outlook, e.g. {0}): ".format(getpass.getuser())).strip()
        password = os.environ.get("EWS_PASSWORD") or getpass.getpass("password (not shown, not stored): ")
        cfg = {"url": url, "username": user, "password": password, "version": ews.DEFAULT_VERSION}
        if opts["domain"]:
            cfg["domain"] = opts["domain"]
        if opts["ca-file"]:
            cfg["ca_file"] = opts["ca-file"]
    parts = urllib.parse.urlsplit(cfg["url"])
    host = parts.hostname
    print("server {0}, user {1}{2}, EWS version header {3}".format(host, cfg["username"], " (domain {0})".format(cfg["domain"]) if cfg.get("domain") else "", cfg["version"]))

    # 1. connection
    started = time.time()
    try:
        conn = ews.Connection(cfg, timeout=15)
        conn._connect()
        say(True, "connected to {0}:{1} in {2:.2f} s".format(host, conn.port, time.time() - started))
    except ews.Unreachable as e:
        say(False, str(e))
        if "CERTIFICATE" in str(e).upper() or "SSL" in str(e).upper():
            print("      the server's certificate is not trusted here: put the CA certificate (PEM) in a file and pass --ca-file /path/ca.pem")
            print("      (and later  \"ca_file\": \"/path/ca.pem\"  in config/ews_credentials); the certificate is never skipped")
        return 1

    # 2. which methods does the server offer?
    try:
        conn._conn.request("POST", conn.path, body=b"", headers={"Content-Type": "text/xml", "Content-Length": "0"})
        resp = conn._conn.getresponse()
        resp.read()
        offered = [v.split(None, 1)[0] for v in (resp.msg.get_all("WWW-Authenticate") or []) if v.strip()]
        say(resp.status == 401, "without credentials the server answers HTTP {0}, offering: {1}".format(resp.status, ", ".join(offered) or "nothing"))
        if "NTLM" not in offered:
            say(False, "NTLM is not among them: this server cannot be reached by this client (Kerberos-only would need another approach)")
            return 1
        if "Basic" in offered:
            print("      (Basic is offered too, but many servers refuse it by policy; this client never tries it)")
    except (OSError, http.client.HTTPException) as e:
        say(False, "no usable answer: {0}: {1}".format(type(e).__name__, e))
        return 1
    finally:
        conn.close()

    # 3 + 4. login and read the inbox
    client = ews.Ews(cfg)
    try:
        started = time.time()
        folder = client.get_folder("inbox")
        say(True, "NTLM login accepted; GetFolder inbox -> \"{0}\", {1} messages, {2} unread ({3:.2f} s)".format(folder["name"], folder["total"], folder["unread"], time.time() - started))
        if opts["calendar"]:
            now = timeutil.berlin_to_utc(timeutil.today_berlin().strftime("%Y-%m-%d"))
            events = client.calendar_view(timeutil.iso_z(now), timeutil.iso_z(now + datetime.timedelta(days=7)))
            say(True, "calendar: {0} entries in the next 7 days".format(len(events)))
        if opts["read"]:
            page = client.find_items("inbox", limit=3)
            say(True, "FindItem: {0} messages in the inbox view; newest: {1}".format(page["total"], "; ".join(
                "{0!r} from {1}".format(m["subject"][:40], (m["from"] or {}).get("address", "?")) for m in page["items"]) or "(none)"))
            if page["items"]:
                item = client.get_item(page["items"][0]["id"])
                say(True, "GetItem: {0} characters of text, {1} attachment(s), read flag {2} (not changed by reading)".format(len(item["body"] or ""), len(item["attachments"]), item["read"]))
                word = (page["items"][0]["subject"] or "").split(" ")[0]
                if word:
                    found = client.find_items("inbox", subject_or_body=word, limit=5)
                    say(True, "search by subject word {0!r}: {1} hit(s)".format(word[:20], len(found["items"])))
        if opts["draft"]:
            made = client.create_draft("ews_probe test - safe to delete", "Created by scripts/ews_probe.py to test saving drafts. Nothing was sent. You can delete this draft.")
            say(True, "CreateItem (SaveOnly): a draft was saved in your Drafts folder (id {0}...)".format((made["id"] or "")[:12]))
        if opts["event"]:
            day = timeutil.today_berlin() + datetime.timedelta(days=1)
            start = timeutil.berlin_to_utc(day.strftime("%Y-%m-%d") + " 03:00")
            made = client.create_event("ews_probe test - safe to delete", timeutil.iso_z(start), timeutil.iso_z(start + datetime.timedelta(minutes=15)))
            say(True, "CreateItem (SendToNone): a calendar entry was created for {0} 03:00 Berlin time (id {1}...), no invitations".format(day, (made["id"] or "")[:12]))
        print("\nAll steps worked: copy the login into config/ews_credentials on the web host and run scripts/check_setup.py there.")
        return 0
    except ews.AuthError as e:
        say(False, str(e))
        print("      NTLM was offered and answered, and refused. Check the password; try the user name in the other forms (name, DOMAIN\\name via --domain DOMAIN, name@your.domain);")
        print("      most servers accept the plain user name without a domain.")
        return 1
    except ews.EwsError as e:
        say(False, "logged in, but Exchange answered: {0}".format(e))
        if "version" in str(e).lower() or "schema" in str(e).lower():
            print("      try another RequestServerVersion: add  \"version\": \"Exchange2013_SP1\"  (or Exchange2010_SP2) to config/ews_credentials")
        return 1
    finally:
        client.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv))

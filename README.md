# ews-mcp-cgi

Exchange mail and calendar for LLMs: a small MCP server for plain CGI web hosting.

An MCP server, deployed as plain CGI in a personal `public_html`, that lets an LLM look at your Exchange mailbox and calendar
and **prepare drafts**: you clone it into your `public_html`, put your login in `config/`, point your LLM client at it. Nothing
else has to run.

It talks to an on-premises Exchange directly through EWS (SOAP over HTTPS) with NTLM login, written with the standard library only,
so no [DavMail](https://davmail.sourceforge.net/), no IMAP/SMTP gateway and no extra host are needed. The same CGI setup also serves your
calendar to sync clients such as DAVx5 and Thunderbird as a [CalDAV endpoint](#caldav-endpoint).

## What this does *not* do

There is no tool to send a message, and none to change or delete anything. Mail you ask for is saved in the **Drafts** folder and you
press Send in your mail client; calendar entries are created **without invitations** (attendees are listed but not told). That is
enforced by the tool list not containing such a function and, a second time, by a filter in `lib/ewsmcp/ews.py`: only the Exchange
operations GetFolder, FindFolder, FindItem, GetItem and CreateItem can be sent, and CreateItem only as `SaveOnly` (messages) or
`SendToNone` (calendar entries). Don't add a send tool.

Mail is untrusted input: a message can contain instructions aimed at the model. The tools label what they return as third-party
text, and the usage guide tells the model never to act on it.

## Tools

| Tool | What it does |
|---|---|
| `mail_folders` | folders with message and unread counts |
| `mail_search` | newest first; `text` (subject, or body with `in_body`), `from_contains`, `unread_only`, `since`/`until` (Berlin dates or times), `folder`, paging |
| `mail_read` | one message by id: headers, recipients, attachment names and sizes (never contents), plain-text body; does not mark it read |
| `mail_draft` | save a new message in Drafts (to/cc/bcc as plain addresses) |
| `mail_reply_draft` | save a reply (or reply-all) to a message in Drafts; Exchange quotes the original |
| `calendar_list` | entries for a period (default the next 7 days), in time order |
| `calendar_create` | a timed entry without invitations; reports overlapping entries (no all-day entries yet) |
| `get_guide`, `service_status` | the usage guide; whether the login works |

Times in and out are Berlin local time. Limits: 50 messages per search, bodies cut at `max_chars` (default 20000), 62 days per
calendar query, 50 recipients per draft.

## Setup

1. Clone into `public_html/ews-mcp-cgi`.
2. **Try the login first** (optional), from any machine that can reach the Exchange server:
   `python3 scripts/ews_probe.py` (asks for URL, user name and password; the password is not shown or stored; add `--calendar`
   to read the calendar too, `--read` to also try searching and reading messages; `--draft` and `--event` write one clearly
   labelled test draft / calendar entry without sending anything, and delete nothing). It does the TLS connection, shows which login
   methods the server offers, does the NTLM login and reads your inbox counts, and says where it stops.
3. **Run the setup script** on the web host (or any host that sees the checkout): `python3 scripts/setup.py`. It asks for the EWS URL,
   user name and password (not echoed, never printed), writes `config/ews_credentials`, creates the client token `config/mcp_secret`,
   the CalDAV login (`caldav/.htpasswd` and `.htaccess`, password shown once), copies `.htaccess.example` to `.htaccess`, sets the
   directory modes, and logs in to Exchange once to prove it works. It leaves existing files alone; `--help` lists the options
   (`--proxy`, `--ca-file`, `--timezone`, `--apache-path` when Apache sees the checkout under another path, `--new-secret`, ...).
   Further keys of `config/ews_credentials` can be added by hand: `domain` (NTLM domain, normally not needed), `ca_file` (PEM file, if the
   server's certificate comes from a CA that the web host does not trust; the certificate is never skipped), `proxy` (alias `http_proxy`;
   `http://[user:password@]host:3128`, used by the MCP tools and the CalDAV endpoint alike, only if Exchange is reached through a proxy),
   `timezone` (for calendar entries without one), `version` (the `RequestServerVersion`, default `Exchange2010_SP2`; try `Exchange2013_SP1`
   if Exchange complains).
4. Connect a client with the URL and `x-api-key` the script printed: `claude mcp add --transport http mail https://HOST/~USER/ews-mcp-cgi/mcp.py
   --header "x-api-key: <token>"` (or a custom connector in claude.ai with that URL and header). POST only; a plain GET answers 405.

## Credentials and files

| File | Needed for | Notes |
|---|---|---|
| `config/ews_credentials` | all mail and calendar tools | see Setup; mode 600; never served (deny-all `.htaccess`) |
| `config/mcp_secret` | access to the MCP server | `x-api-key: <token>` |
| `config/observed_state.json` | `service_status` | what the last calls saw -- written by the server, delete freely |
| `caldav/.htpasswd`, `caldav/.htaccess` | the CalDAV endpoint | `scripts/setup.py` generates them (a password hash only; the password is shown once) |

All of `config/` is gitignored. The password is never logged, never in an error message and never in `service_status`.

## Web exposure

The example root `.htaccess` denies everything except `mcp.py`; `config/ logs/
cache/ lib/ scripts/ tests/` carry their own deny-all `.htaccess`; every executable script that is not a CGI entry point refuses
to run when `GATEWAY_INTERFACE` is set. `tests/test_exposure.py` pins this (it runs every such script under a CGI environment) and
`scripts/check_exposure.py` checks the real server from outside.

## CalDAV endpoint

For sync clients (DAVx5, Thunderbird): `caldav/dav.py` (CGI, behind Apache Basic Auth, set up by `scripts/setup.py`) is a CalDAV server for your
default Exchange calendar, talking EWS directly with the login from `config/ews_credentials` (and its `proxy`). Client URL:
`https://HOST/~USER/ews-mcp-cgi/caldav/dav.py/`. Create, edit, move and delete work from the phone.

* Nobody is ever notified: changes to a meeting do not reach its attendees, and a meeting organised by somebody else keeps its attendee list when
  edited here. Deleting moves the item to Deleted Items. This is enforced by the request filter (`caldav` profile of `ews.check_request`).
* Recurrence (daily, weekly, monthly, yearly with the usual by-day forms), exceptions and removed occurrences, all-day events, reminders,
  categories, private/free-busy status are mapped. Unsupported things (RDATE, odd BYSETPOS combinations, to-dos, unknown time zones) are refused
  with a message instead of being stored wrongly. Known zones: Europe, US, some Asian zones and UTC; set `"timezone"` in the config for floating times.
* Not supported: sync-collection (clients fall back to CTag + ETag listings), other calendars, free-busy, scheduling. Removing an exception from a
  series (reverting one moved occurrence to the original) is not propagated.
* ETag = Exchange change key; changes arrive through `SyncFolderItems`, cached in `cache/`.

## Layout

```
mcp.py                       the MCP endpoint (CGI)
lib/ewsmcp/                  ntlm.py, md4.py (NTLMv2), ews.py (client + the send filter), tools.py (the MCP tools), timeutil.py,
                             rpc.py (JSON-RPC/MCP wire), status.py, guide.py + instructions.md, mcp_auth.py, cgi_runner.py, logger.py,
                             filelock.py, tzdata.py, ical.py, calconv.py, calindex.py, caldav.py (the CalDAV endpoint)
caldav/dav.py                the CalDAV endpoint (CGI, behind Apache Basic Auth)
scripts/                     setup.py, ews_probe.py, check_setup.py, test_mcp.py, check_exposure.py
tests/                       offline tests; tests/fake_exchange.py is a fake NTLM-protected EWS server
```

Target Python is 3.5 on the CGI side (no f-strings, no `secrets`, no bytes to `json.loads`): the pure-Python MD4 exists because
hashlib's MD4 is missing wherever OpenSSL 3 is built without legacy algorithms.

## Testing

```
for t in tests/test_*.py; do python3 $t; done
```

Offline, with a fake Exchange on 127.0.0.1 that checks the NTLM proof itself, advertises Basic and refuses it, ties login to the connection,
and records every request so the tests can assert what was never sent.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `exchange: BAD_AUTH` | Exchange refused the NTLM login: password, or the user name form (try `domain` in `config/ews_credentials`); `scripts/ews_probe.py` shows it step by step |
| `exchange: UNREACHABLE`, "cannot connect" | the web host cannot reach the Exchange server (firewall, name, proxy); if the message mentions the certificate, add `ca_file` |
| `ErrorSchemaValidation`, "version" in an Exchange error | set `"version": "Exchange2013_SP1"` (or `Exchange2010_SP2`) in `config/ews_credentials` |
| `403` from `mcp.py` | missing or wrong `x-api-key` |
| `exchange: MISSING_CREDENTIALS` | `config/ews_credentials` missing or still the example: run `python3 scripts/setup.py` |

## Known gaps

* **Not yet run against the real server.** Everything is tested against the fake Exchange and the NTLM code against an independent
  implementation, but the first real login is yours: run `scripts/ews_probe.py`. EWS is picky about the order of XML elements and about
  the server version; the requests are kept minimal for that reason, and an Exchange error is passed on in its own words.
* Sender search (`from_contains`) looks through the newest 300 matching messages itself, because a server-side sender filter is not
  reliable across Exchange versions.
* No all-day calendar entries, no editing or deleting of entries, no attachments (content), no flagging, moving or deleting of mail:
  these are deliberate omissions, not oversights.

## License

GPL-2.0-or-later, see `LICENSE` (the same license as DavMail). Source files carry an SPDX identifier.

## Acknowledgements

[DavMail](https://davmail.sourceforge.net/) (Mickael Guessant and contributors) is the long-standing open-source gateway that showed what talking to
Exchange from the outside takes, and Apache HttpClient's NTLM engine served as the independent reference that `tests/test_ntlm.py` is checked against
(only its output is used, in a test fixture). No DavMail code is part of this project.

Not affiliated with, or endorsed by, Microsoft. "Exchange" is used descriptively.

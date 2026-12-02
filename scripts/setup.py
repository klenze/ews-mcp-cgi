#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Set up (or repair) the logins of this installation, then check them.

    python3 scripts/setup.py [options]

Creates what is missing and leaves what exists alone (use the --new-* options to replace things):

  config/ews_credentials   the Exchange login (asked for; the password is not echoed and never printed)
  config/mcp_secret        the x-api-key the MCP client must send (generated, shown when created)
  caldav/.htpasswd, caldav/.htaccess   Apache Basic Auth for the CalDAV endpoint (password generated, shown once)
  .htaccess                copy of .htaccess.example, if there is none
  config/ logs/ cache/     mode 0700

and finally logs in to Exchange once to show that it works (--no-check skips that).

Options:
  --url URL             EWS URL, e.g. https://mail.example.org/EWS/Exchange.asmx   (asked for if not given)
  --user NAME           Exchange user name (asked for)
  --domain DOMAIN       NTLM domain, if the user name needs one
  --proxy URL           HTTP proxy for the connection to Exchange
  --timezone NAME       zone for calendar entries without one, e.g. "W. Europe Standard Time"
  --ca-file FILE        CA certificate that signs the Exchange server's certificate
  --reconfigure         ask for the Exchange login again even if config/ews_credentials exists
  --new-secret          replace config/mcp_secret (clients must be updated)
  --caldav-user NAME    user name for the CalDAV endpoint (default davx5)
  --new-caldav-password replace the CalDAV password
  --no-caldav           do not touch caldav/
  --apache-path DIR     where Apache sees this checkout (default: this host's path; matters when the web host mounts it elsewhere)
  --base-url URL        public URL of this directory, only used to print ready-to-paste URLs
  --no-check            do not log in to Exchange at the end

Python-3.5-safe: no f-strings.
"""
import os
import sys

if os.environ.get("GATEWAY_INTERFACE"):      # not a CGI script: refuse before doing anything else
    sys.stdout.write("Status: 403 Forbidden\r\nContent-Type: text/plain\r\n\r\nThis is not a CGI script.\n")
    sys.exit(1)

import base64
import getpass
import hashlib
import json
import shutil
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lib"))

ALPHABET = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


def apr1(password, salt):
    """Apache's $apr1$ MD5 password hash (what `openssl passwd -apr1` and htpasswd -m make); every Apache can check it."""
    pw, salt = password.encode("utf-8"), salt.encode("ascii")
    magic = b"$apr1$"
    final = hashlib.md5(pw + salt + pw).digest()
    ctx = pw + magic + salt
    for i in range(len(pw), 0, -16):
        ctx += final[:min(16, i)]
    i = len(pw)
    while i:
        ctx += b"\0" if i & 1 else pw[:1]
        i >>= 1
    final = hashlib.md5(ctx).digest()
    for i in range(1000):
        c = pw if i & 1 else final
        if i % 3:
            c += salt
        if i % 7:
            c += pw
        c += final if i & 1 else pw
        final = hashlib.md5(c).digest()

    def enc(a, b, c, n):
        v = (final[a] << 16) | (final[b] << 8) | final[c]
        return "".join(ALPHABET[(v >> (6 * k)) & 0x3f] for k in range(n))
    out = enc(0, 6, 12, 4) + enc(1, 7, 13, 4) + enc(2, 8, 14, 4) + enc(3, 9, 15, 4) + enc(4, 10, 5, 4) + "".join(ALPHABET[(final[11] >> (6 * k)) & 0x3f] for k in range(2))
    return "$apr1${0}${1}".format(salt.decode("ascii"), out)


def random_text(n, alphabet="ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"):
    out = ""
    while len(out) < n:
        out += "".join(alphabet[b % len(alphabet)] for b in os.urandom(n) if b < 256 - 256 % len(alphabet))
    return out[:n]


def write_private(path, text, mode=0o600):
    tmp = "{0}.{1}.tmp".format(path, os.getpid())
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def parse(argv):
    flags = {"--reconfigure", "--new-secret", "--new-caldav-password", "--no-caldav", "--no-check"}
    values = {"--url", "--user", "--domain", "--proxy", "--timezone", "--ca-file", "--caldav-user", "--apache-path", "--base-url"}
    opts, it = {}, iter(argv[1:])
    for a in it:
        if a in flags:
            opts[a[2:]] = True
        elif a in values:
            try:
                opts[a[2:]] = next(it)
            except StopIteration:
                return None
        else:
            return None
    return opts


def ask(prompt, default=None, secret=False):
    text = "{0}{1}: ".format(prompt, " [{0}]".format(default) if default else "")
    value = (getpass.getpass(text) if secret else input(text)).strip()
    return value or default or ""


def setup_exchange(opts, say):
    path = os.path.join(ROOT, "config", "ews_credentials")
    if os.path.exists(path) and not opts.get("reconfigure"):
        say("kept   config/ews_credentials (use --reconfigure to enter it again)")
        return
    interactive = sys.stdin.isatty()
    url = opts.get("url") or (ask("EWS URL (https://HOST/EWS/Exchange.asmx)") if interactive else "")
    user = opts.get("user") or (ask("Exchange user name") if interactive else "")
    if not url or not user:
        sys.exit("error: the EWS URL and user name are needed (--url, --user, or run this in a terminal)")
    password = os.environ.get("EWS_PASSWORD") or (getpass.getpass("Exchange password (not shown): ") if interactive else "")
    if not password:
        sys.exit("error: no password (type it when asked, or put it in the environment variable EWS_PASSWORD for this one run)")
    data = {"url": url, "username": user, "password": password}
    for key, opt in (("domain", "domain"), ("proxy", "proxy"), ("timezone", "timezone"), ("ca_file", "ca-file")):
        if opts.get(opt):
            data[key] = opts[opt]
    write_private(path, json.dumps(data, indent=2) + "\n")
    say("wrote  config/ews_credentials (mode 600)")


def setup_secret(opts, say):
    path = os.path.join(ROOT, "config", "mcp_secret")
    if os.path.exists(path) and not opts.get("new-secret"):
        say("kept   config/mcp_secret")
        return None
    token = random_text(64, "0123456789abcdef")
    write_private(path, "# MCP server authorization -- add this header to your LLM client config:\nx-api-key: {0}\n".format(token))
    say("wrote  config/mcp_secret (mode 600)")
    return token


def setup_caldav(opts, say):
    d = os.path.join(ROOT, "caldav")
    htpasswd = os.path.join(d, ".htpasswd")
    if os.path.exists(htpasswd) and not opts.get("new-caldav-password"):
        say("kept   caldav/.htpasswd (use --new-caldav-password to replace the password)")
        return None
    user = opts.get("caldav-user", "davx5")
    if not user or any(c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-" for c in user):
        sys.exit("error: the CalDAV user name may contain only letters, digits, . _ -")
    password = random_text(28)
    apache_root = (opts.get("apache-path") or ROOT).rstrip("/")
    old = umask_open()
    try:
        with open(htpasswd, "w") as f:
            f.write("{0}:{1}\n".format(user, apr1(password, random_text(8, ALPHABET))))
        with open(os.path.join(d, ".htaccess"), "w") as f:
            f.write("# Generated by scripts/setup.py -- host-specific, not tracked in git.\nOptions +ExecCGI -Indexes\nAddHandler cgi-script .py\n\n"
                    "AuthType Basic\nAuthName \"CalDAV\"\nAuthUserFile {0}/caldav/.htpasswd\nRequire valid-user\n".format(apache_root))
    finally:
        os.umask(old)
    say("wrote  caldav/.htpasswd and caldav/.htaccess (AuthUserFile {0}/caldav/.htpasswd)".format(apache_root))
    if "apache-path" not in opts:
        say("note   AuthUserFile is this host's path; if Apache sees the checkout elsewhere, re-run with --new-caldav-password --apache-path DIR")
    return user, password


def umask_open():
    return os.umask(0o022)      # Apache's own user must be able to read these (a password hash, no secret)


def setup_root_htaccess(say):
    target, example = os.path.join(ROOT, ".htaccess"), os.path.join(ROOT, ".htaccess.example")
    if os.path.exists(target):
        say("kept   .htaccess")
    elif os.path.exists(example):
        shutil.copyfile(example, target)
        os.chmod(target, 0o644)
        say("wrote  .htaccess (copy of .htaccess.example)")


def main(argv):
    opts = parse(argv)
    if opts is None:
        sys.stderr.write(__doc__)
        return 2
    lines = []

    def say(text):
        print(text)
        lines.append(text)
    for name in ("config", "logs", "cache"):
        path = os.path.join(ROOT, name)
        os.makedirs(path, exist_ok=True)
        os.chmod(path, 0o700)
    setup_exchange(opts, say)
    token = setup_secret(opts, say)
    caldav = None if opts.get("no-caldav") else setup_caldav(opts, say)
    setup_root_htaccess(say)
    base = opts.get("base-url", "https://HOST/~USER/ews-mcp-cgi").rstrip("/")
    print("\nMCP client (claude.ai connector or `claude mcp add`):")
    print("  URL:     {0}/mcp.py".format(base))
    print("  header:  x-api-key: {0}".format(token if token else "(the value in config/mcp_secret)"))
    if caldav:
        print("\nCalDAV client (e.g. DAVx5 \"Login with URL and user name\"), shown once:")
        print("  URL:       {0}/caldav/dav.py/".format(base))
        print("  user:      {0}".format(caldav[0]))
        print("  password:  {0}".format(caldav[1]))
    if not opts.get("no-check"):
        print("\nChecking the Exchange login ...")
        from ewsmcp import status
        result = status.overview(verify=True)
        print(status.format_text(result))
        if result["services"]["exchange"]["state"] != "OK":
            print("\nIt does not work yet: fix config/ews_credentials (python3 scripts/setup.py --reconfigure), or see python3 scripts/ews_probe.py --help.")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

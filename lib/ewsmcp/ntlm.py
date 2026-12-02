# SPDX-License-Identifier: GPL-2.0-or-later
"""NTLMv2 client authentication (MS-NLMP), enough for HTTP: the three messages of the handshake, nothing else.

No signing, sealing or session security is negotiated: the HTTP exchange that follows is protected by TLS. A server
that insists on channel binding (Extended Protection) will refuse this; the servers it was written for do not (DavMail's Java
client authenticates without it).

  type1 = negotiate_message()
  ... send "Authorization: NTLM <base64(type1)>", read the 401 and its "WWW-Authenticate: NTLM <base64>" ...
  type3 = authenticate_message(type2_bytes, user, password, domain="", workstation="")

The pieces (NT hash, NTLMv2 response, AV pairs) are separate functions so they can be tested against the specification's
vectors and against another implementation.

Python-3.5-safe: no f-strings.
"""
import sys
if __name__ == "__main__":
    sys.exit("ewsmcp.ntlm is a library module, not a standalone script")

import base64
import hashlib
import hmac
import os
import struct
import time

from .md4 import md4

SIGNATURE = b"NTLMSSP\x00"

NEGOTIATE_UNICODE = 0x00000001
REQUEST_TARGET = 0x00000004
NEGOTIATE_SIGN = 0x00000010
NEGOTIATE_SEAL = 0x00000020
NEGOTIATE_NTLM = 0x00000200
ALWAYS_SIGN = 0x00008000
EXTENDED_SESSIONSECURITY = 0x00080000
TARGET_INFO = 0x00800000
NEGOTIATE_VERSION = 0x02000000
NEGOTIATE_128 = 0x20000000
KEY_EXCH = 0x40000000
NEGOTIATE_56 = 0x80000000

# The same request flags as Apache HttpClient's NTLM engine (what DavMail uses, known to work against such servers),
# minus the version field: no signing, sealing or key exchange is asked for.
CLIENT_FLAGS = NEGOTIATE_UNICODE | NEGOTIATE_NTLM | ALWAYS_SIGN | EXTENDED_SESSIONSECURITY | NEGOTIATE_128 | NEGOTIATE_56
KEEP_FROM_SERVER = (NEGOTIATE_UNICODE | REQUEST_TARGET | NEGOTIATE_NTLM | ALWAYS_SIGN | EXTENDED_SESSIONSECURITY | TARGET_INFO
                    | NEGOTIATE_128 | NEGOTIATE_56)

AV_EOL, AV_NB_COMPUTER, AV_NB_DOMAIN, AV_DNS_COMPUTER, AV_DNS_DOMAIN, AV_DNS_TREE, AV_FLAGS, AV_TIMESTAMP = 0, 1, 2, 3, 4, 5, 6, 7
_FILETIME_EPOCH_OFFSET = 116444736000000000        # 100 ns between 1601-01-01 and 1970-01-01


class NtlmError(Exception):
    pass


def nt_hash(password):
    return md4(password.encode("utf-16-le"))


def ntowf_v2(user, domain, nt_hash_bytes):
    return hmac.new(nt_hash_bytes, (user.upper() + domain).encode("utf-16-le"), hashlib.md5).digest()


def filetime(now=None):
    return struct.pack("<Q", int((time.time() if now is None else now) * 10000000) + _FILETIME_EPOCH_OFFSET)


def negotiate_message(domain="", workstation=""):
    """The Type 1 message. Domain and workstation are left out (the server knows its own)."""
    return SIGNATURE + struct.pack("<I", 1) + struct.pack("<I", CLIENT_FLAGS) + struct.pack("<HHI", 0, 0, 32) + struct.pack("<HHI", 0, 0, 32)


def parse_av_pairs(blob):
    """[(id, value bytes), ...] up to and including the terminator."""
    pairs, pos = [], 0
    while pos + 4 <= len(blob):
        av_id, av_len = struct.unpack("<HH", blob[pos:pos + 4])
        value = blob[pos + 4:pos + 4 + av_len]
        if len(value) != av_len:
            raise NtlmError("truncated AV pair in the server's challenge")
        pairs.append((av_id, value))
        pos += 4 + av_len
        if av_id == AV_EOL:
            break
    return pairs


def build_av_pairs(pairs):
    out = b""
    for av_id, value in pairs:
        if av_id != AV_EOL:
            out += struct.pack("<HH", av_id, len(value)) + value
    return out + struct.pack("<HH", AV_EOL, 0)


class Challenge(object):
    """The parsed Type 2 message."""

    def __init__(self, raw):
        if len(raw) < 32 or raw[:8] != SIGNATURE or struct.unpack("<I", raw[8:12])[0] != 2:
            raise NtlmError("the server's answer is not an NTLM challenge message")
        self.raw = raw
        self.flags = struct.unpack("<I", raw[20:24])[0]
        self.server_challenge = raw[24:32]
        self.target_info = b""
        if len(raw) >= 48 and self.flags & TARGET_INFO:
            length, _alloc, offset = struct.unpack("<HHI", raw[40:48])
            self.target_info = raw[offset:offset + length]
            if len(self.target_info) != length:
                raise NtlmError("truncated target information in the server's challenge")
        self.av_pairs = parse_av_pairs(self.target_info) if self.target_info else []

    def av(self, av_id):
        for pid, value in self.av_pairs:
            if pid == av_id:
                return value
        return None


def ntlmv2_response(nt_hash_bytes, user, domain, server_challenge, client_challenge, timestamp, target_info_pairs):
    """(NtChallengeResponse, LmChallengeResponse, SessionBaseKey) as defined in MS-NLMP 3.3.2."""
    key = ntowf_v2(user, domain, nt_hash_bytes)
    blob = (b"\x01\x01" + b"\x00" * 6 + timestamp + client_challenge + b"\x00" * 4
            + build_av_pairs(target_info_pairs) + b"\x00" * 4)
    proof = hmac.new(key, server_challenge + blob, hashlib.md5).digest()
    lm = hmac.new(key, server_challenge + client_challenge, hashlib.md5).digest() + client_challenge
    session_base_key = hmac.new(key, proof, hashlib.md5).digest()
    return proof + blob, lm, session_base_key


def authenticate_message(challenge_bytes, user, password, domain="", workstation="", client_challenge=None, now=None):
    """The Type 3 message answering `challenge_bytes`. (No MIC is sent: the servers this is meant for do not require one,
    and the client it mirrors does not send one either.)"""
    ch = Challenge(challenge_bytes)
    client_challenge = client_challenge if client_challenge is not None else os.urandom(8)
    server_time = ch.av(AV_TIMESTAMP)
    timestamp = server_time if server_time is not None else filetime(now)
    pairs = [(i, v) for i, v in ch.av_pairs if i != AV_EOL]
    nt_resp, lm_resp, _session_base_key = ntlmv2_response(nt_hash(password), user, domain, ch.server_challenge, client_challenge, timestamp, pairs)

    flags = ch.flags & KEEP_FROM_SERVER
    if not flags & NEGOTIATE_UNICODE:
        raise NtlmError("the server does not offer Unicode NTLM")
    header_len = 64
    fields = [lm_resp, nt_resp, domain.encode("utf-16-le"), user.encode("utf-16-le"), workstation.encode("utf-16-le"), b""]
    offset = header_len
    descriptors = b""
    for value in fields:
        descriptors += struct.pack("<HHI", len(value), len(value), offset)
        offset += len(value)
    return SIGNATURE + struct.pack("<I", 3) + descriptors + struct.pack("<I", flags) + b"".join(fields)


def header_value(message):
    return "NTLM " + base64.b64encode(message).decode("ascii")


def parse_header(value):
    """The raw bytes from a 'WWW-Authenticate: NTLM <base64>' header value, or None if it carries no token."""
    parts = value.strip().split(None, 1)
    if len(parts) != 2 or parts[0].upper() != "NTLM":
        return None
    try:
        return base64.b64decode(parts[1].strip())
    except (ValueError, TypeError):
        raise NtlmError("the NTLM token in the server's answer is not valid base64")

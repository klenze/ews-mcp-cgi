#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""MD4 and NTLMv2 against published vectors and against Apache HttpClient's NTLM engine (what DavMail uses).

    python3 tests/test_ntlm.py

The "Java" fixture was produced once with HttpClient 4.5.14 (NTLMEngineImpl.generateType3Msg) for the challenge below and the
made-up login alice / S3cret-Passw0rd: a different implementation, written by someone else, answering the same challenge.
"""
import base64
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib"))

from ewsmcp import ntlm  # noqa: E402
from ewsmcp.md4 import md4  # noqa: E402

T2 = ("TlRMTVNTUAACAAAADgAOADgAAAAFgomiESIzRFVmd4gAAAAAAAAAAI4AjgBGAAAABgGxHQAAAA9FAFgAQQBNAFAATABFAAIADgBFAFgAQQBNAFAATABFAAEADABFAFgAQwBIADAAMQAEABYAZQB4AGEAbQBwAGwAZQAuAG8AcgBnAAMAJABlAHgAYwBoADAAMQAuAGUAeABhAG0AcABsAGUALgBvAHIAZwAFABYAZQB4AGEAbQBwAGwAZQAuAG8AcgBnAAcACAAAAFr2TPXUAQAAAAA=")
T3_JAVA = ("TlRMTVNTUAADAAAAGAAYAEgAAAC+AL4AYAAAAAAAAAAeAQAACgAKAB4BAAAAAAAAKAEAAAAAAAAoAQAABYKJogUBKAoAAAAPZ8pFLd+6lY5elcIFPeJwYqq3qtjbBX24VLR9uDeMLK1FUvMw9mI7YAEBAAAAAAAA0NQDX2SC3QE+q64B15nDfQAAAAACAA4ARQBYAEEATQBQAEwARQABAAwARQBYAEMASAAwADEABAAWAGUAeABhAG0AcABsAGUALgBvAHIAZwADACQAZQB4AGMAaAAwADEALgBlAHgAYQBtAHAAbABlAC4AbwByAGcABQAWAGUAeABhAG0AcABsAGUALgBvAHIAZwAHAAgAAABa9kz11AEAAAAAAAAAAGEAbABpAGMAZQA=")
USER, PASSWORD = "alice", "S3cret-Passw0rd"


def secbuf(msg, at):
    length, _alloc, offset = struct.unpack("<HHI", msg[at:at + 8])
    return msg[offset:offset + length]


def u(s):
    return s.encode("utf-16-le")


class Md4Tests(unittest.TestCase):
    def test_rfc1320_vectors(self):
        vectors = {b"": "31d6cfe0d16ae931b73c59d7e0c089c0", b"a": "bde52cb31de33e46245e05fbdbd6fb24", b"abc": "a448017aaf21d8525fc10ae87aa6729d",
                   b"message digest": "d9130a8164549fe818874806e1c7014b", b"abcdefghijklmnopqrstuvwxyz": "d79e1c308aa5bbcdeea8ed63df412da9",
                   b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789": "043f8582f241db351ce627e153e7f0e4",
                   b"1234567890" * 8: "e33b4ddc9c38f2199c3e7b164fcc0536"}
        for message, digest in vectors.items():
            self.assertEqual(md4(message).hex(), digest, message[:20])

    def test_padding_around_the_block_boundaries(self):
        # The RFC vectors above already cross a block (62 and 80 bytes); here only that lengths either side of 56 and 64
        # give distinct 16-byte digests and are stable.
        digests = [md4(b"x" * n) for n in (54, 55, 56, 57, 63, 64, 65, 119, 120, 128)]
        self.assertEqual(len(set(digests)), len(digests))
        self.assertTrue(all(len(d) == 16 for d in digests))
        self.assertEqual(md4(b"x" * 64), md4(b"x" * 64))


class SpecVectorTests(unittest.TestCase):
    """MS-NLMP section 4.2: User / Domain / Password."""

    def test_nt_hash_and_ntowf_v2(self):
        self.assertEqual(ntlm.nt_hash("Password").hex(), "a4f49c406510bdcab6824ee7c30fd852")
        self.assertEqual(ntlm.ntowf_v2("User", "Domain", ntlm.nt_hash("Password")).hex(), "0c868a403bfd7a93a3001ef22ef02e3f")

    def test_ntlmv2_response(self):
        pairs = [(ntlm.AV_NB_DOMAIN, u("Domain")), (ntlm.AV_NB_COMPUTER, u("Server"))]
        nt, lm, session_base_key = ntlm.ntlmv2_response(ntlm.nt_hash("Password"), "User", "Domain", bytes.fromhex("0123456789abcdef"), b"\xaa" * 8, b"\x00" * 8, pairs)
        self.assertEqual(nt[:16].hex(), "68cd0ab851e51c96aabc927bebef6a1c")
        self.assertEqual(lm.hex(), "86c35097ac9cec102554764a57cccc19aaaaaaaaaaaaaaaa")
        self.assertEqual(session_base_key.hex(), "8de40ccadbc14a82f15cb0ad0de95ca3")
        self.assertEqual(nt[16:18], b"\x01\x01")
        self.assertEqual(nt[24:32], b"\x00" * 8, "the timestamp")
        self.assertEqual(nt[32:40], b"\xaa" * 8, "the client challenge")


class JavaCrossCheckTests(unittest.TestCase):
    def setUp(self):
        self.t3 = base64.b64decode(T3_JAVA)
        self.nt = secbuf(self.t3, 20)
        self.blob = self.nt[16:]

    def test_the_java_fixture_is_what_we_think_it_is(self):
        self.assertEqual(secbuf(self.t3, 28).decode("utf-16-le"), "")           # domain
        self.assertEqual(secbuf(self.t3, 36).decode("utf-16-le"), USER)
        self.assertEqual(len(self.nt), 16 + len(self.blob))

    def test_our_response_is_byte_for_byte_the_one_the_other_implementation_computed(self):
        challenge = ntlm.Challenge(base64.b64decode(T2))
        client_challenge, timestamp = self.blob[16:24], self.blob[8:16]
        pairs = [p for p in ntlm.parse_av_pairs(self.blob[28:-4]) if p[0] != ntlm.AV_EOL]
        mine, _lm, _key = ntlm.ntlmv2_response(ntlm.nt_hash(PASSWORD), USER, "", challenge.server_challenge, client_challenge, timestamp, pairs)
        self.assertEqual(mine, self.nt)

    def test_a_wrong_password_would_have_been_noticed(self):
        challenge = ntlm.Challenge(base64.b64decode(T2))
        pairs = [p for p in ntlm.parse_av_pairs(self.blob[28:-4]) if p[0] != ntlm.AV_EOL]
        other, _lm, _key = ntlm.ntlmv2_response(ntlm.nt_hash("wrong"), USER, "", challenge.server_challenge, self.blob[16:24], self.blob[8:16], pairs)
        self.assertNotEqual(other[:16], self.nt[:16])

    def test_the_domain_and_the_user_name_case_matter_as_the_spec_says(self):
        challenge = ntlm.Challenge(base64.b64decode(T2))
        pairs = [p for p in ntlm.parse_av_pairs(self.blob[28:-4]) if p[0] != ntlm.AV_EOL]
        args = (challenge.server_challenge, self.blob[16:24], self.blob[8:16], pairs)
        base = ntlm.ntlmv2_response(ntlm.nt_hash(PASSWORD), USER, "", *args)[0][:16]
        self.assertEqual(ntlm.ntlmv2_response(ntlm.nt_hash(PASSWORD), USER.upper(), "", *args)[0][:16], base, "the user name is upper-cased")
        self.assertNotEqual(ntlm.ntlmv2_response(ntlm.nt_hash(PASSWORD), USER, "EXAMPLE", *args)[0][:16], base)


class MessageTests(unittest.TestCase):
    def test_type1(self):
        m = ntlm.negotiate_message()
        self.assertEqual((m[:8], struct.unpack("<I", m[8:12])[0]), (b"NTLMSSP\x00", 1))
        flags = struct.unpack("<I", m[12:16])[0]
        self.assertEqual(flags, ntlm.CLIENT_FLAGS)
        self.assertTrue(flags & ntlm.NEGOTIATE_NTLM and flags & ntlm.NEGOTIATE_UNICODE and flags & ntlm.EXTENDED_SESSIONSECURITY)
        self.assertFalse(flags & (ntlm.NEGOTIATE_SIGN | ntlm.NEGOTIATE_SEAL | ntlm.KEY_EXCH), "no signing or key exchange is requested")
        self.assertEqual(len(m), 32)

    def test_type3_answers_the_challenge_and_verifies_like_a_server_would(self):
        t2 = base64.b64decode(T2)
        t3 = ntlm.authenticate_message(t2, USER, PASSWORD, domain="EXAMPLE", workstation="PC1", client_challenge=b"\x01" * 8)
        self.assertEqual((t3[:8], struct.unpack("<I", t3[8:12])[0]), (b"NTLMSSP\x00", 3))
        lm, nt, domain, user, workstation, key = [secbuf(t3, 12 + 8 * i) for i in range(6)]
        self.assertEqual((domain.decode("utf-16-le"), user.decode("utf-16-le"), workstation.decode("utf-16-le"), key), ("EXAMPLE", USER, "PC1", b""))
        blob = nt[16:]
        self.assertEqual(blob[16:24], b"\x01" * 8, "our client challenge")
        self.assertEqual(blob[8:16], ntlm.Challenge(t2).av(ntlm.AV_TIMESTAMP), "the server's own timestamp is used when it sends one")
        server = ntlm.Challenge(t2)
        key = ntlm.ntowf_v2(USER, "EXAMPLE", ntlm.nt_hash(PASSWORD))
        import hashlib
        import hmac
        self.assertEqual(nt[:16], hmac.new(key, server.server_challenge + blob, hashlib.md5).digest(), "what the server recomputes")
        self.assertEqual(lm[:16], hmac.new(key, server.server_challenge + b"\x01" * 8, hashlib.md5).digest())
        self.assertEqual(struct.unpack("<I", t3[60:64])[0] & (ntlm.NEGOTIATE_SIGN | ntlm.NEGOTIATE_SEAL | ntlm.KEY_EXCH), 0)

    def test_without_a_server_timestamp_the_clock_is_used(self):
        pairs = [(ntlm.AV_NB_DOMAIN, u("EXAMPLE"))]
        info = ntlm.build_av_pairs(pairs)
        t2 = (ntlm.SIGNATURE + struct.pack("<I", 2) + struct.pack("<HHI", 0, 0, 56) + struct.pack("<I", 0xA2898205) + b"\x11" * 8 + b"\0" * 8
              + struct.pack("<HHI", len(info), len(info), 56) + b"\0" * 8 + info)
        t3 = ntlm.authenticate_message(t2, USER, PASSWORD, now=1700000000.0)
        blob = secbuf(t3, 20)[16:]
        self.assertEqual(struct.unpack("<Q", blob[8:16])[0], int(1700000000.0 * 10000000) + 116444736000000000)

    def test_target_info_is_echoed_into_the_response_unchanged(self):
        t3 = ntlm.authenticate_message(base64.b64decode(T2), USER, PASSWORD)
        blob = secbuf(t3, 20)[16:]
        self.assertEqual(ntlm.parse_av_pairs(blob[28:-4]), ntlm.Challenge(base64.b64decode(T2)).av_pairs)

    def test_random_client_challenges_differ(self):
        a = ntlm.authenticate_message(base64.b64decode(T2), USER, PASSWORD)
        b = ntlm.authenticate_message(base64.b64decode(T2), USER, PASSWORD)
        self.assertNotEqual(secbuf(a, 20), secbuf(b, 20))


class ParsingTests(unittest.TestCase):
    def test_garbage_and_wrong_messages_are_refused_clearly(self):
        for bad in (b"", b"short", b"NTLMSSP\x00\x01\x00\x00\x00" + b"\0" * 40, b"NOTNTLMS" + b"\x02\x00\x00\x00" + b"\0" * 40):
            with self.assertRaises(ntlm.NtlmError):
                ntlm.Challenge(bad)

    def test_truncated_target_info_is_refused(self):
        raw = base64.b64decode(T2)
        with self.assertRaises(ntlm.NtlmError):
            ntlm.Challenge(raw[:-10])

    def test_av_pairs(self):
        c = ntlm.Challenge(base64.b64decode(T2))
        self.assertEqual(c.av(ntlm.AV_NB_DOMAIN).decode("utf-16-le"), "EXAMPLE")
        self.assertEqual(c.av(ntlm.AV_DNS_COMPUTER).decode("utf-16-le"), "exch01.example.org")
        self.assertIsNone(c.av(ntlm.AV_FLAGS))
        self.assertEqual(c.server_challenge.hex(), "1122334455667788")
        with self.assertRaises(ntlm.NtlmError):
            ntlm.parse_av_pairs(struct.pack("<HH", 2, 50) + b"ab")

    def test_header_values(self):
        raw = base64.b64decode(T2)
        self.assertEqual(ntlm.parse_header("NTLM " + T2), raw)
        self.assertEqual(ntlm.parse_header("ntlm   " + T2 + " "), raw)
        self.assertIsNone(ntlm.parse_header("NTLM"))
        self.assertIsNone(ntlm.parse_header("Negotiate abc"))
        self.assertEqual(ntlm.header_value(b"abc"), "NTLM YWJj")
        with self.assertRaises(ntlm.NtlmError):
            ntlm.parse_header("NTLM !!!notbase64!!!")

    def test_a_password_with_non_ascii_characters(self):
        self.assertEqual(ntlm.nt_hash("pässwörd"), md4("pässwörd".encode("utf-16-le")))
        self.assertNotEqual(ntlm.nt_hash("päss"), ntlm.nt_hash("pass"))


if __name__ == "__main__":
    unittest.main()

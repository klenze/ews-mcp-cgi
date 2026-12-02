# SPDX-License-Identifier: GPL-2.0-or-later
"""MD4 in pure Python (RFC 1320).

NTLM needs MD4 (the "NT hash" of a password), but hashlib's md4 is missing wherever OpenSSL 3 is built without legacy
algorithms, which includes the usual web hosts. This is only used to derive the NT hash of one short password.

Python-3.5-safe: no f-strings.
"""
import sys
if __name__ == "__main__":
    sys.exit("ewsmcp.md4 is a library module, not a standalone script")

import struct

_MASK = 0xFFFFFFFF
_ROUND2_ORDER = (0, 4, 8, 12, 1, 5, 9, 13, 2, 6, 10, 14, 3, 7, 11, 15)
_ROUND3_ORDER = (0, 8, 4, 12, 2, 10, 6, 14, 1, 9, 5, 13, 3, 11, 7, 15)


def _rotl(x, n):
    x &= _MASK
    return ((x << n) | (x >> (32 - n))) & _MASK


def md4(data):
    """The 16-byte MD4 digest of `data` (bytes)."""
    a, b, c, d = 0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476
    length_bits = (len(data) * 8) & 0xFFFFFFFFFFFFFFFF
    data = data + b"\x80" + b"\x00" * ((55 - len(data)) % 64) + struct.pack("<Q", length_bits)
    for offset in range(0, len(data), 64):
        x = struct.unpack("<16I", data[offset:offset + 64])
        aa, bb, cc, dd = a, b, c, d
        for j in range(16):                                   # round 1: F = (b & c) | (~b & d)
            t = _rotl(a + ((b & c) | (~b & d)) + x[j], (3, 7, 11, 19)[j % 4])
            a, b, c, d = d, t, b, c
        for j in range(16):                                   # round 2: G = majority(b, c, d)
            t = _rotl(a + ((b & c) | (b & d) | (c & d)) + x[_ROUND2_ORDER[j]] + 0x5A827999, (3, 5, 9, 13)[j % 4])
            a, b, c, d = d, t, b, c
        for j in range(16):                                   # round 3: H = b ^ c ^ d
            t = _rotl(a + (b ^ c ^ d) + x[_ROUND3_ORDER[j]] + 0x6ED9EBA1, (3, 9, 11, 15)[j % 4])
            a, b, c, d = d, t, b, c
        a, b, c, d = (a + aa) & _MASK, (b + bb) & _MASK, (c + cc) & _MASK, (d + dd) & _MASK
    return struct.pack("<4I", a, b, c, d)

#!/usr/bin/env python3
"""Shared crypto for the MusicCast Link tools — stdlib only.

Reverse-engineered from the network-module application `/app/vx79` in Yamaha
firmware `R0407-0286.bin` (RX-V681/RX-V781/RX-A760/RX-A860, Ver.2.86) and
`R0432-0287.bin` (RX-V683/RX-A770/RX-A870, Ver.2.87). See
`docs/protocol-notes.md` ("Link audio encryption") for the derivation.

No Yamaha key material is stored here. The 128-byte Link secret is located in a
`vx79` binary you supply and identified by `LINK_SECRET_SHA256`; firmware
container keys come from a `keys.ukf` file you supply (unixtract's format).

Contents:
- `aes128_cbc_decrypt` — small pure-Python AES-128 (decrypt only), because the
  standard library has no AES.
- `mac`, `link_key` — the Link key derivation (`dist/datmgr/mcast_crypto.c`).
- `find_link_secret` — locate the secret inside a `vx79` binary.
"""

from __future__ import annotations

import hashlib

# SHA-256 of the 128-byte ASCII secret used by mcast_crypto.c (identical in the
# 2016 RX-V681 and 2017 RX-A870 firmware, and valid for RX-V6A fw 1.77 traffic).
LINK_SECRET_SHA256 = "54c69c0db9271e077d48456932db3857189bd38f64b26e03ad462207563ca365"
LINK_SECRET_LEN = 128

# --------------------------------------------------------------------------
# AES-128 (FIPS-197), decryption only.
# --------------------------------------------------------------------------


def _xtime(a: int) -> int:
    a <<= 1
    return (a ^ 0x11B) & 0xFF if a & 0x100 else a


def _gmul(a: int, b: int) -> int:
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = _xtime(a)
        b >>= 1
    return r


def _build_sbox() -> tuple[list[int], list[int]]:
    sbox = [0] * 256
    for x in range(256):
        # multiplicative inverse in GF(2^8) (0 maps to 0), then affine transform
        inv = 0 if x == 0 else next(y for y in range(1, 256) if _gmul(x, y) == 1)
        s = inv
        for shift in range(1, 5):
            s ^= ((inv << shift) | (inv >> (8 - shift))) & 0xFF
        sbox[x] = s ^ 0x63
    inv_sbox = [0] * 256
    for i, v in enumerate(sbox):
        inv_sbox[v] = i
    return sbox, inv_sbox


_SBOX, _INV_SBOX = _build_sbox()
_MUL = {c: [_gmul(x, c) for x in range(256)] for c in (9, 11, 13, 14)}


def _expand_key(key: bytes) -> list[list[int]]:
    if len(key) != 16:
        raise ValueError("AES-128 key must be 16 bytes")
    w = [list(key[i : i + 4]) for i in range(0, 16, 4)]
    rcon = 1
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = t[1:] + t[:1]
            t = [_SBOX[b] for b in t]
            t[0] ^= rcon
            rcon = _xtime(rcon)
        w.append([a ^ b for a, b in zip(w[i - 4], t)])
    return [sum(w[r * 4 : r * 4 + 4], []) for r in range(11)]


def _decrypt_block(rk: list[list[int]], block: bytes) -> bytes:
    s = [b ^ k for b, k in zip(block, rk[10])]
    m9, m11, m13, m14 = _MUL[9], _MUL[11], _MUL[13], _MUL[14]
    for rnd in range(9, -1, -1):
        # InvShiftRows (state is column-major: index = 4*col + row)
        s = [s[(4 * ((c - r) % 4)) + r] for c in range(4) for r in range(4)]
        s = [_INV_SBOX[b] for b in s]
        s = [b ^ k for b, k in zip(s, rk[rnd])]
        if rnd:
            out = []
            for c in range(4):
                a0, a1, a2, a3 = s[4 * c : 4 * c + 4]
                out += [
                    m14[a0] ^ m11[a1] ^ m13[a2] ^ m9[a3],
                    m9[a0] ^ m14[a1] ^ m11[a2] ^ m13[a3],
                    m13[a0] ^ m9[a1] ^ m14[a2] ^ m11[a3],
                    m11[a0] ^ m13[a1] ^ m9[a2] ^ m14[a3],
                ]
            s = out
    return bytes(s)


def aes128_cbc_decrypt(key: bytes, iv: bytes, data: bytes) -> bytes:
    """AES-128-CBC decrypt without unpadding. `len(data)` must be a multiple of 16."""
    if len(data) % 16:
        raise ValueError("ciphertext length is not a multiple of 16")
    rk = _expand_key(key)
    out = bytearray()
    prev = iv
    for i in range(0, len(data), 16):
        blk = data[i : i + 16]
        out += bytes(a ^ b for a, b in zip(_decrypt_block(rk, blk), prev))
        prev = blk
    return bytes(out)


def pkcs7_unpad(data: bytes) -> bytes | None:
    """Return data without PKCS#7 padding, or None if the padding is invalid."""
    if not data:
        return None
    n = data[-1]
    if 1 <= n <= 16 and data[-n:] == bytes([n]) * n:
        return data[:-n]
    return None


# --------------------------------------------------------------------------
# Link key derivation (vx79: mcast_crypto.c)
# --------------------------------------------------------------------------


def mac(key16: bytes, *parts: bytes) -> bytes:
    """vx79's HMAC-SHA256 variant (function @0xc546c in RX-V681 fw 2.86).

    Differs from RFC 2104: the key is zero-padded to 32 bytes (not the 64-byte
    SHA-256 block), and the raw 16-byte key is hashed again after the inner pad:

        SHA256((K32 ^ 0x5c) || SHA256((K32 ^ 0x36) || key16 || parts...))
    """
    k = key16 + b"\0" * 16
    ipad = bytes(b ^ 0x36 for b in k)
    opad = bytes(b ^ 0x5c for b in k)
    inner = hashlib.sha256(ipad + key16 + b"".join(parts)).digest()
    return hashlib.sha256(opad + inner).digest()


def link_key(seed16: bytes, secret: bytes) -> bytes:
    """Derive the AES-128 key from a packet's 16-byte session seed (@0xc5598)."""
    t = mac(seed16, secret)
    v = mac(seed16, secret, t)
    return v[16:32]


def find_link_secret(binary: bytes) -> bytes | None:
    """Find the 128-byte Link secret in a vx79 binary by its SHA-256."""
    alnum = set(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789")
    run = 0
    for i, b in enumerate(binary):
        run = run + 1 if b in alnum else 0
        if run >= LINK_SECRET_LEN:
            cand = binary[i - LINK_SECRET_LEN + 1 : i + 1]
            if hashlib.sha256(cand).hexdigest() == LINK_SECRET_SHA256:
                return cand
    return None

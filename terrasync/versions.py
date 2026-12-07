"""Read the game release number a save file was written by.

A Terraria build refuses to load a world or player saved by a newer release, so syncing must
not hand a newer file to an older game (the mobile version lags the PC one).

- ``.wld``: the first 4 bytes are the release number (int32, little endian).
- ``.plr``: AES-128-CBC encrypted with the game's fixed key; the release number is the first
  4 bytes of the decrypted data, so only the first block is decrypted (pure Python, no deps).
"""
from __future__ import annotations

import struct

PLR_KEY = "h3y_gUyZ".encode("utf-16-le")  # also the IV

HEADER_BYTES = 16


def _rotl8(x, s):
    return ((x << s) | (x >> (8 - s))) & 0xFF


def _make_sbox():
    sbox = [0] * 256
    p = q = 1
    while True:
        p = p ^ ((p << 1) & 0xFF) ^ (0x1B if p & 0x80 else 0)
        q ^= q << 1
        q ^= q << 2
        q ^= q << 4
        q &= 0xFF
        if q & 0x80:
            q ^= 0x09
        sbox[p] = q ^ _rotl8(q, 1) ^ _rotl8(q, 2) ^ _rotl8(q, 3) ^ _rotl8(q, 4) ^ 0x63
        if p == 1:
            break
    sbox[0] = 0x63
    return sbox


SBOX = _make_sbox()
INV_SBOX = [0] * 256
for _i, _v in enumerate(SBOX):
    INV_SBOX[_v] = _i


def _gmul(a, b):
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = ((a << 1) ^ 0x1B) & 0xFF if a & 0x80 else a << 1
        b >>= 1
    return r


def _expand_key(key: bytes) -> list[list[int]]:
    w = [list(key[i:i + 4]) for i in range(0, 16, 4)]
    rcon = 1
    for i in range(4, 44):
        t = list(w[i - 1])
        if i % 4 == 0:
            t = [SBOX[b] for b in t[1:] + t[:1]]
            t[0] ^= rcon
            rcon = _gmul(rcon, 2)
        w.append([a ^ b for a, b in zip(w[i - 4], t)])
    return [sum(w[4 * r:4 * r + 4], []) for r in range(11)]


def aes128_decrypt_block(key: bytes, block: bytes) -> bytes:
    rk = _expand_key(key)
    s = [b ^ k for b, k in zip(block, rk[10])]
    for rnd in range(9, -1, -1):
        s = [s[r + 4 * ((c - r) % 4)] for c in range(4) for r in range(4)]  # InvShiftRows
        s = [INV_SBOX[b] for b in s]
        s = [b ^ k for b, k in zip(s, rk[rnd])]
        if rnd:
            out = []
            for c in range(4):
                a0, a1, a2, a3 = s[4 * c:4 * c + 4]
                out += [_gmul(a0, 14) ^ _gmul(a1, 11) ^ _gmul(a2, 13) ^ _gmul(a3, 9),
                        _gmul(a0, 9) ^ _gmul(a1, 14) ^ _gmul(a2, 11) ^ _gmul(a3, 13),
                        _gmul(a0, 13) ^ _gmul(a1, 9) ^ _gmul(a2, 14) ^ _gmul(a3, 11),
                        _gmul(a0, 11) ^ _gmul(a1, 13) ^ _gmul(a2, 9) ^ _gmul(a3, 14)]
            s = out
    return bytes(s)


def release_from_header(key: str, header: bytes) -> int | None:
    """key is the sync key (e.g. players/X.plr); header is the file's first 16 bytes."""
    if len(header) < HEADER_BYTES:
        return None
    name = key.lower()
    if name.endswith(".wld"):
        raw = header[:4]
    elif name.endswith(".plr"):
        plain = aes128_decrypt_block(PLR_KEY, header[:16])
        raw = bytes(a ^ b for a, b in zip(plain[:4], PLR_KEY[:4]))
    else:
        return None
    rel = struct.unpack("<i", raw)[0]
    return rel if 0 < rel < 100000 else None

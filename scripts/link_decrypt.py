#!/usr/bin/env python3
"""Decrypt captured MusicCast Link (MCST) audio packets to a WavPack stream.

Each MCST audio packet carries, after a 120-byte header:

    seed[16] || IV[16] || AES-128-CBC(key, PKCS#7(fragment))

Header fields used (big-endian):
  0x0C  u32 flags: 0x01000000 encrypted, 0x40000000 first fragment,
        0x80000000 last fragment (vx79 bfb94/bf200)
  0x38  u16 payload length (bytes after the header)
  0x3E  u8  data type: 1 = raw PCM, 2 = WavPack, 3 / 131 = non-audio (sent plain)

A block too big for one datagram is split. Each fragment is encrypted on its own
(same seed, its own IV and padding). Fragments are decrypted and joined from the
first-fragment flag to the last-fragment flag. A packet with the encrypted flag
clear is taken as plaintext, as the receiver does.

where `key = link_key(seed, SECRET)` (see `mc_crypto.py` and
`docs/protocol-notes.md`). The seed is per session and sent in the clear, so
decryption needs only the 128-byte secret from the network-module firmware.
That secret is not part of this repository. Pass it with `--secret`, or let the
script extract it from a `vx79` binary with `--vx79` (see `yamaha_fw_unpack.py`).

Input: the `ciphertext-mcst.jsonl` format written by `capture_reference.py`
(one `{"hex": ...}` per packet), or a classic libpcap `.pcap` (e.g. from
`capture.sh`); UDP payloads starting with `MCST` are used. Identical consecutive
packets (the 2x redundancy) are dropped.

Output: the decrypted WavPack blocks concatenated into a `.wv` file. Raw PCM
blocks (type 1, YXC link_audio_quality "uncompressed") go to `<output>.pcm`:
16-bit little-endian stereo, sample rate not carried in the packet (48 kHz seen).
Decode the `.wv`
with `wvunpack out.wv` (WavPack tools) or `ffmpeg -i out.wv out.wav`. The
embedded RIFF header reports a length of 0, so wvunpack warns about "extra
samples". This is harmless.

    ./scripts/link_decrypt.py --vx79 fw/R0407/app/vx79 \
        reference/link-audio-1khz/ciphertext-mcst.jsonl -o link.wv
"""

from __future__ import annotations

import argparse
import json
import struct
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mc_crypto import (  # noqa: E402
    LINK_SECRET_LEN,
    LINK_SECRET_SHA256,
    aes128_cbc_decrypt,
    find_link_secret,
    link_key,
    pkcs7_unpad,
)

MCST_HEADER_LEN = 0x78  # 120: the 16-byte seed starts here, then IV, then ciphertext
FLAG_ENCRYPTED = 0x01000000
FLAG_FIRST = 0x40000000
FLAG_LAST = 0x80000000
TYPE_PCM, TYPE_WAVPACK = 1, 2


def read_jsonl(path: Path) -> list[bytes]:
    with path.open() as f:
        return [bytes.fromhex(json.loads(line)["hex"]) for line in f if line.strip()]


def read_pcap(path: Path) -> list[bytes]:
    """Minimal classic-pcap reader: Ethernet/Linux-SLL -> IPv4 -> UDP payloads starting with MCST."""
    data = path.read_bytes()
    magic = data[:4]
    if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
        end = "<"
    elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
        end = ">"
    else:
        raise SystemExit(f"{path}: not a classic pcap file (pcapng is not supported; convert with editcap -F pcap)")
    linktype = struct.unpack(end + "I", data[20:24])[0]
    l2 = {1: 14, 113: 16}.get(linktype)
    if l2 is None:
        raise SystemExit(f"{path}: unsupported link type {linktype}")
    out, off = [], 24
    while off + 16 <= len(data):
        incl = struct.unpack(end + "I", data[off + 8 : off + 12])[0]
        frame = data[off + 16 : off + 16 + incl]
        off += 16 + incl
        ethertype = frame[l2 - 2 : l2]
        if ethertype == b"\x81\x00":  # 802.1Q VLAN tag
            l2v, ethertype = l2 + 4, frame[l2 + 2 : l2 + 4]
        else:
            l2v = l2
        if ethertype != b"\x08\x00":
            continue
        ip = frame[l2v:]
        if len(ip) < 20 or ip[9] != 17:
            continue
        udp = ip[(ip[0] & 0x0F) * 4 :]
        payload = udp[8:]
        if payload[:4] == b"MCST":
            out.append(payload)
    return out


def load_secret(args: argparse.Namespace) -> bytes:
    if args.secret:
        secret = Path(args.secret).read_bytes()
    else:
        secret = find_link_secret(Path(args.vx79).read_bytes())
        if secret is None:
            raise SystemExit(f"{args.vx79}: Link secret not found (expected SHA-256 {LINK_SECRET_SHA256})")
    if len(secret) != LINK_SECRET_LEN:
        raise SystemExit(f"secret must be {LINK_SECRET_LEN} bytes, got {len(secret)}")
    return secret


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--vx79", help="vx79 binary from an unpacked firmware (secret is located by hash)")
    src.add_argument("--secret", help="file holding the raw 128-byte secret")
    ap.add_argument("capture", type=Path, help=".jsonl (capture_reference.py format) or classic .pcap")
    ap.add_argument("-o", "--output", type=Path, default=Path("link.wv"), help="WavPack output (default: link.wv)")
    args = ap.parse_args()

    secret = load_secret(args)
    packets = read_pcap(args.capture) if args.capture.suffix in (".pcap", ".cap") else read_jsonl(args.capture)

    stats: Counter[str] = Counter()
    keys: dict[bytes, bytes] = {}
    out = bytearray()
    pcm = bytearray()
    pending: bytearray | None = None  # fragments of the block being reassembled
    prev = None
    for pkt in packets:
        if pkt == prev:
            stats["duplicate"] += 1
            continue
        prev = pkt
        if pkt[:4] != b"MCST" or len(pkt) < MCST_HEADER_LEN:
            stats["not MCST"] += 1
            continue
        flags = int.from_bytes(pkt[0x0C:0x10], "big")
        plen = int.from_bytes(pkt[0x38:0x3A], "big")
        dtype = pkt[0x3E]
        body = pkt[MCST_HEADER_LEN : MCST_HEADER_LEN + plen]
        if len(body) != plen:
            stats["truncated packet"] += 1
            continue

        if flags & FLAG_ENCRYPTED:
            ct = body[32:]
            if len(ct) < 16 or len(ct) % 16:
                stats["bad ciphertext size"] += 1
                continue
            seed, iv = body[:16], body[16:32]
            key = keys.get(seed)
            if key is None:
                key = keys[seed] = link_key(seed, secret)
            frag = pkcs7_unpad(aes128_cbc_decrypt(key, iv, ct))
            if frag is None:
                stats["bad padding"] += 1
                pending = None  # a lost fragment spoils the whole block
                continue
        else:
            frag = body
            stats["unencrypted packet"] += 1

        if flags & FLAG_FIRST:
            if pending is not None:
                stats["incomplete block dropped"] += 1
            pending = bytearray()
        elif pending is None:
            stats["orphan fragment"] += 1
            continue
        pending += frag
        if not flags & FLAG_LAST:
            stats["fragment (joined)"] += 1
            continue
        block, pending = bytes(pending), None

        if dtype == TYPE_WAVPACK:
            if block[:4] != b"wvpk":
                stats["WavPack type, bad magic"] += 1
                continue
            out += block
            stats["WavPack blocks"] += 1
        elif dtype == TYPE_PCM:
            pcm += block
            stats["PCM blocks"] += 1
        else:
            stats[f"non-audio type {dtype}"] += 1

    args.output.write_bytes(out)
    print(f"packets: {len(packets)}  sessions (distinct seeds): {len(keys)}")
    for k, v in stats.most_common():
        print(f"  {k}: {v}")
    print(f"wrote {len(out)} bytes of WavPack to {args.output}")
    if pcm:
        pcm_path = args.output.with_suffix(".pcm")
        pcm_path.write_bytes(pcm)
        print(f"wrote {len(pcm)} bytes of raw PCM (s16le stereo) to {pcm_path}")
    return 0 if (stats["WavPack blocks"] or stats["PCM blocks"]) else 1


if __name__ == "__main__":
    sys.exit(main())

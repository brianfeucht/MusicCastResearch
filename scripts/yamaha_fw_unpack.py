#!/usr/bin/env python3
"""Unpack old-format Yamaha AV receiver firmware (`R0xxx-yyyy.bin`) and its root filesystems.

This format is used by the 2016–2017 MusicCast receivers, e.g. `R0407-0286.bin`
(RX-V681/RX-V781/RX-A760/RX-A860 Ver.2.86) and `R0432-0287.bin`
(RX-V683/RX-A770/RX-A870 Ver.2.87). Newer `MID:…/DGT:YES` packages (RX-A880
family, MusicCast BAR 40) use a different, still-unbroken format.

Layout (follows unixtract's `yamaha_av` extractor):
- 0x400-byte header, AES-128-CBC with a per-model key/IV; the first 16 plaintext
  bytes are a known ID that identifies the model. It holds an update type (5), a
  16-byte content key and a table of up to 32 entry sizes.
- Each entry is padded to 1 KiB and AES-128-CBC encrypted with the content key
  (same IV). Entries starting `DB 8E` are compressed images: a 16-byte header,
  then 32-bit-byteswapped `DB 8E` sections of zlib data. `AA AA … AAAAAAAA`
  markers split parts. Parts that are `newc` cpio archives are extracted.

The per-model keys are not included here. Supply unixtract's key file
(https://github.com/theubusu/unixtract, `src/keys.ukf`, collection `YAMAHA_AV`).

    ./scripts/yamaha_fw_unpack.py --keys keys.ukf R0407-0286.bin -o fw/R0407

The Link application is then at `fw/R0407/part2_2/app/vx79`; pass it to
`link_decrypt.py --vx79`.
"""

from __future__ import annotations

import argparse
import re
import struct
import sys
import zlib
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mc_crypto import aes128_cbc_decrypt, find_link_secret  # noqa: E402


def load_keys(path: Path) -> list[tuple[str, bytes, bytes, bytes]]:
    txt = path.read_text()
    start = txt.index('collection "YAMAHA_AV"')
    sec = txt[start : txt.index("\n}", start)]
    ents = re.findall(
        r'"([^"]+)"\s*:\s*\{\s*x"([0-9a-fA-F]+)"\s*,\s*x"([0-9a-fA-F]+)"\s*,\s*x"([0-9a-fA-F]+)"\s*\}', sec
    )
    return [(n, bytes.fromhex(k), bytes.fromhex(iv), bytes.fromhex(i)) for n, k, iv, i in ents]


def split_image(data: bytes) -> list[bytes]:
    """Decompress a DB8E image into its parts."""
    _, _, _, decomp = struct.unpack(">HHII", data[:12])
    img = bytearray(data[16 : 16 + decomp])
    for i in range(0, len(img) // 4 * 4, 4):
        img[i : i + 4] = img[i : i + 4][::-1]
    parts, buf, p = [], bytearray(), 0
    while p < decomp:
        magic, _, comp, size = struct.unpack(">HHII", img[p : p + 12])
        p += 16
        if magic == 0xAAAA and size == 0xAAAAAAAA:
            parts.append(bytes(buf))
            buf = bytearray()
            continue
        if magic != 0xDB8E:
            raise ValueError(f"bad section magic {magic:#x} at {p - 16:#x}")
        buf += zlib.decompress(bytes(img[p : p + comp]))
        p += (comp + 3) // 4 * 4
    if buf:
        parts.append(bytes(buf))
    return parts


def extract_cpio(data: bytes, dest: Path) -> int:
    """Extract a newc cpio archive: regular files and directories only, no path escapes."""
    count, off = 0, 0
    root = dest.resolve()
    while off + 110 <= len(data):
        hdr = data[off : off + 110]
        if hdr[:6] not in (b"070701", b"070702"):
            raise ValueError(f"bad cpio header at {off:#x}")
        f = [int(hdr[6 + 8 * i : 14 + 8 * i], 16) for i in range(13)]
        mode, fsize, nsize = f[1], f[6], f[11]
        name = data[off + 110 : off + 110 + nsize - 1].decode(errors="replace")
        off = (off + 110 + nsize + 3) & ~3
        body = data[off : off + fsize]
        off = (off + fsize + 3) & ~3
        if name == "TRAILER!!!":
            break
        rel = PurePosixPath(name)
        if rel.is_absolute() or ".." in rel.parts or name in ("", "."):
            continue
        target = (dest / rel).resolve()
        if root not in target.parents and target != root:
            continue
        kind = mode & 0o170000
        if kind == 0o040000:
            target.mkdir(parents=True, exist_ok=True)
        elif kind == 0o100000:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body)
            target.chmod(mode & 0o755)
            count += 1
    return count


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--keys", type=Path, required=True, help="unixtract keys.ukf (YAMAHA_AV collection)")
    ap.add_argument("firmware", type=Path, help="R0xxx-yyyy.bin")
    ap.add_argument("-o", "--outdir", type=Path, required=True)
    args = ap.parse_args()

    fw = args.firmware.read_bytes()
    keys = load_keys(args.keys)
    match = next((k for k in keys if aes128_cbc_decrypt(k[1], k[2], fw[:16]) == k[3]), None)
    if match is None:
        raise SystemExit("no key in keys.ukf matches this firmware (newer MID:/DGT:YES files are unsupported)")
    name, key, iv, _ = match
    hdr = aes128_cbc_decrypt(key, iv, fw[:0x400])
    update_type, content_key = hdr[32], hdr[48:64]
    sizes = [s for s in struct.unpack("<32I", hdr[64:192]) if s]
    print(f"key {name}, update type {update_type}, {len(sizes)} entries")
    if update_type != 5:
        raise SystemExit("unsupported update type")

    args.outdir.mkdir(parents=True, exist_ok=True)
    pos = 0x400
    for n, size in enumerate(sizes, 1):
        padded = (size + 1023) // 1024 * 1024
        data = aes128_cbc_decrypt(content_key, iv, fw[pos : pos + padded])[:size]
        pos += padded
        (args.outdir / f"entry{n}.bin").write_bytes(data)
        line = f"entry {n:2d}: {size:9d} bytes"
        if data[:2] == b"\xdb\x8e":
            for p, part in enumerate(split_image(data), 1):
                (args.outdir / f"entry{n}_{p}.bin").write_bytes(part)
                line += f"\n  part {n}_{p}: {len(part)} bytes"
                if part[:6] in (b"070701", b"070702"):
                    d = args.outdir / f"part{n}_{p}"
                    files = extract_cpio(part, d)
                    line += f" (cpio, {files} files -> {d})"
                    vx79 = d / "app" / "vx79"
                    if vx79.is_file():
                        ok = find_link_secret(vx79.read_bytes()) is not None
                        line += f"\n    {vx79}: Link secret {'present' if ok else 'NOT found'}"
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())

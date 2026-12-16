#!/usr/bin/env python3
"""Capture a known-plaintext ciphertext vector from the MusicCast Link stream.

The Link audio payload is AES-128-CBC encrypted WavPack (see
`docs/protocol-notes.md`, "Link audio encryption"). This records the raw MCST
packets captured while a **pure 1 kHz sine** plays into the receiver. The sine is
a signal we generate ourselves, so it is unambiguous and carries no third-party
content. `link_decrypt.py` turns the capture back into audio, which should be a
clean 1 kHz tone, so this is a self-contained validation vector.

The full packets are saved verbatim: a 120-byte MCST header, then the session
seed, the per-packet IV and the ciphertext.

If most packets are only ~232 bytes, the receiver is distributing **silence**
(WavPack encodes a silent 1,024-frame block in ~70 bytes). The script warns when
that happens: check the tone is actually playing on the distributed input.

This plays no audio itself. Drive the tone from any HDMI-distributing input
(e.g. a Shield playing `captures/tones/sine_1khz.wav` in VLC — generate it with
`codec_test.py` first). Your hardware only; drives and restores the receiver's
distribution state.

    ./scripts/capture_reference.py --receiver 192.0.2.10 \
        --client-ip 192.0.2.20 --client-mac AABBCCDDEEFF --seconds 20
"""

from __future__ import annotations

import argparse
import json
import math
import struct
import sys
import urllib.request
import wave
from datetime import UTC, datetime
from pathlib import Path

# scripts/ is not a package; codec_test lives beside us.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from codec_test import capture  # noqa: E402

OUT_DIR = Path("reference/link-audio-1khz")
MCST_HEADER_LEN = 0x78  # 120; then seed[16], IV[16], ciphertext
CIPHERTEXT_OFFSET = MCST_HEADER_LEN + 32
SILENCE_PACKET_LEN = 240  # 120 + 32 + a ~70-byte silent WavPack block, padded


def yxc(host: str, path: str) -> dict:
    url = f"http://{host}/YamahaExtendedControl/v1/{path}"
    with urllib.request.urlopen(url, timeout=6) as r:  # noqa: S310
        return json.loads(r.read().decode())


def write_reference_tone(path: Path) -> None:
    """A short, canonical copy of the exact plaintext (48 kHz, stereo, 1 kHz,
    0.5 amplitude) — enough to fully specify the signal without a 100 MB file."""
    if path.exists():
        return
    sr = 48000
    period = bytearray()
    for n in range(48):  # 1 kHz at 48 kHz repeats every 48 samples
        v = int(0.5 * 32767 * math.sin(2 * math.pi * 1000 * n / sr))
        period += struct.pack("<hh", v, v)
    one_second = bytes(period) * (sr // 48)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(sr)
        for _ in range(5):  # 5 s is plenty; the tone is perfectly periodic
            w.writeframes(one_second)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--receiver", required=True)
    ap.add_argument("--client-ip", required=True)
    ap.add_argument("--client-mac", required=True)
    ap.add_argument("--seconds", type=int, default=20)
    ap.add_argument("--server-zone", default="main")
    ap.add_argument("--out", default=str(OUT_DIR))
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    try:
        info = yxc(args.receiver, "system/getDeviceInfo")
        model = info.get("model_name")
        fw = info.get("system_version")
    except Exception:  # noqa: BLE001
        model, fw = "unknown", "unknown"
    try:
        recv_in = yxc(args.receiver, "main/getStatus").get("input")
    except Exception:  # noqa: BLE001
        recv_in = "unknown"

    print(f"Receiver {model} fw {fw}, input {recv_in!r}, server_zone {args.server_zone}")
    print(f"Capturing {args.seconds}s of the 1 kHz sine ciphertext ...")
    pkts = capture(args.receiver, args.client_ip, bytes.fromhex(args.client_mac),
                   args.seconds, args.server_zone)
    if not pkts:
        print("NO PACKETS captured — is the 1 kHz tone playing on the distributed input?")
        return 1

    # Ciphertext: one packet per line, full bytes hex-encoded.
    cipher_path = out / "ciphertext-mcst.jsonl"
    payload_bytes = 0
    with cipher_path.open("w") as f:
        for i, p in enumerate(pkts):
            payload_bytes += max(0, len(p) - CIPHERTEXT_OFFSET)
            f.write(json.dumps({"i": i, "len": len(p), "hex": p.hex()}) + "\n")

    write_reference_tone(out / "plaintext-sine_1khz.wav")

    # Quick sanity numbers so the capture's encryptedness is self-evident.
    from collections import Counter
    blob = b"".join(bytes(p[CIPHERTEXT_OFFSET:]) for p in pkts)
    median_len = sorted(len(p) for p in pkts)[len(pkts) // 2]
    if median_len <= SILENCE_PACKET_LEN:
        print(f"WARNING: median packet is {median_len} bytes, which is the size of a WavPack "
              "SILENCE frame. The tone is probably not reaching Link; check the source and input.")
    ent = -sum((c / len(blob)) * math.log2(c / len(blob)) for c in Counter(blob).values())

    meta = {
        "captured_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "receiver_model": model,
        "receiver_firmware": fw,
        "receiver_input": recv_in,
        "server_zone": args.server_zone,
        "packets": len(pkts),
        "header_bytes_per_packet": MCST_HEADER_LEN,
        "median_packet_bytes": median_len,
        "ciphertext_payload_bytes": payload_bytes,
        "payload_entropy_bits_per_byte": round(ent, 4),
        "plaintext": "pure 1 kHz sine, 48 kHz, stereo, 0.5 amplitude (see plaintext-sine_1khz.wav)",
    }
    (out / "capture-meta.json").write_text(json.dumps(meta, indent=2) + "\n")

    print(f"  packets={len(pkts)} ciphertext_payload={payload_bytes} B entropy={ent:.4f}")
    print(f"  wrote {cipher_path}")
    print(f"  wrote {out/'plaintext-sine_1khz.wav'}")
    print(f"  wrote {out/'capture-meta.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

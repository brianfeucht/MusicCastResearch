#!/usr/bin/env python3
"""Capture a known-plaintext ciphertext vector from the MusicCast Link stream.

The Link audio payload is encrypted with a per-session keystream (see
`docs/protocol-notes.md`). This records the raw MCST packets captured while a
**pure 1 kHz sine** — a signal we generate ourselves, so it is unambiguous and
carries no third-party content — plays into the receiver. Anyone who later
recovers the key/keystream can decrypt these bytes and confirm the result decodes
back to a clean 1 kHz tone. That makes this a self-contained validation vector.

Because the keystream is *per-session*, the vector is only meaningful together
with everything the receiver sent in the same session: the full packets are saved
verbatim (136-byte MCST header + ciphertext payload), since the header is where
any nonce / counter / session material would live.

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
            payload_bytes += max(0, len(p) - 136)
            f.write(json.dumps({"i": i, "len": len(p), "hex": p.hex()}) + "\n")

    write_reference_tone(out / "plaintext-sine_1khz.wav")

    # Quick sanity numbers so the capture's encryptedness is self-evident.
    from collections import Counter
    blob = b"".join(bytes(p[136:]) for p in pkts)
    ent = -sum((c / len(blob)) * math.log2(c / len(blob)) for c in Counter(blob).values())

    meta = {
        "captured_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "receiver_model": model,
        "receiver_firmware": fw,
        "receiver_input": recv_in,
        "server_zone": args.server_zone,
        "packets": len(pkts),
        "header_bytes_per_packet": 136,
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

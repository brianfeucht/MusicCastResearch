#!/usr/bin/env python3
"""Decide plain-codec vs. encrypted for the MusicCast Link stream (issue #34).

Play a KNOWN signal into ANY input the receiver distributes over Link (any HDMI or
analog input works — network/DLNA sources do NOT distribute), then capture and
analyze. A pure 1 kHz sine is the discriminator: a plain codec turns a stationary
tone into *repeating* frames (low unique ratio); encryption makes every packet
unique regardless of the audio.

Two ways to feed the tone in:

  A. External source (recommended — no cables to the laptop). Play the tone from a
     device already wired to an HDMI input, e.g. the Nvidia Shield:
       1. Get captures/tones/sine_1khz.wav onto the Shield (USB stick, or a network
          share / `adb push`). Run this script once first to generate it. It is a
          10-minute file, so just press play once -- no looping to set up.
       2. Play it in VLC on the Shield.
       3. On the receiver, select the Shield's HDMI input.
       4. Run with --external-source and --input <that input>, e.g. --input hdmi2.

  B. This laptop's HDMI out (needs the buried HDMI port):
       1. Connect laptop HDMI -> receiver HDMI1 (USB-C->HDMI is fine).
       2. On the receiver, select HDMI1.
       3. macOS: System Settings > Sound > Output > select the receiver.
       4. Run without --external-source; the script plays the tone via afplay.

Either way, this host must answer YXC on port 80: to accept a client into a group,
the master fetches `system/getFeatures` from it (see docs/protocol-notes.md). Point
`--client-ip` at a host that serves a minimal MusicCast/YXC responder there.

Then:
  # External source on the Shield's HDMI2:
  ./scripts/codec_test.py --receiver 192.0.2.10 --client-ip 192.0.2.20 \
      --client-mac AABBCCDDEEFF --external-source --input hdmi2

  # Laptop HDMI into HDMI1:
  ./scripts/codec_test.py --receiver 192.0.2.10 --client-ip 192.0.2.20 \
      --client-mac AABBCCDDEEFF

Drives the receiver's distribution state (restores it on exit). Your hardware only.
"""

from __future__ import annotations

import argparse
import json
import math
import struct
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
import wave
from collections import Counter
from pathlib import Path

TONE_DIR = Path("captures/tones")
CTRL_PORT = 51300
DATA_PORT = 51301


# ---- test signals -------------------------------------------------------

def _open_wav(name: str):
    w = wave.open(str(TONE_DIR / name), "wb")  # noqa: SIM115 -- caller uses `with`
    w.setnchannels(2)
    w.setsampwidth(2)
    w.setframerate(48000)
    return w


def gen_tones() -> dict[str, Path]:
    TONE_DIR.mkdir(parents=True, exist_ok=True)
    sr = 48000
    files = {}

    # 1 kHz sine, 10 minutes: long enough to outlast the whole test with no
    # looping to set up. A 1 kHz tone at 48 kHz repeats exactly every 48 samples,
    # so build one period and repeat it -- exact, and fast even for ~115 MB.
    sine = TONE_DIR / "sine_1khz.wav"
    if not sine.exists():
        period = bytearray()
        for n in range(48):
            v = int(0.5 * 32767 * math.sin(2 * math.pi * 1000 * n / sr))
            period += struct.pack("<hh", v, v)
        one_second = bytes(period) * (sr // 48)  # 1000 periods == 1 s
        with _open_wav("sine_1khz.wav") as w:
            for _ in range(600):  # seconds
                w.writeframes(one_second)
    files["sine_1khz.wav"] = sine

    def write(name: str, dur: int, sample) -> None:
        p = TONE_DIR / name
        if not p.exists():
            frames = bytearray()
            for n in range(sr * dur):
                v = int(0.5 * 32767 * sample(n))
                frames += struct.pack("<hh", v, v)
            with _open_wav(name) as w:
                w.writeframes(bytes(frames))
        files[name] = p

    def sweep(n: int) -> float:
        freq = 100 + 9900 * (n / (sr * 30))  # 100 Hz -> 10 kHz over 30 s
        return math.sin(2 * math.pi * freq * n / sr)

    write("silence.wav", 30, lambda _n: 0.0)
    write("sweep.wav", 30, sweep)
    return files


# ---- YXC + capture ------------------------------------------------------

def yxc(host: str, path: str, body: dict | None = None) -> dict:
    url = f"http://{host}/YamahaExtendedControl/v1/{path}"
    data = json.dumps(body).encode() if body is not None else None
    with urllib.request.urlopen(url, data=data, timeout=6) as r:  # noqa: S310
        return json.loads(r.read().decode())


def capture(receiver: str, client_ip: str, client_mac: bytes, seconds: int,
            server_zone: str = "main") -> list[bytes]:
    """Form the group, answer the 0x0004 hello, return de-duped MCST audio packets."""
    import selectors
    import socket

    sel = selectors.DefaultSelector()
    reply_sock = None
    socks = []
    for port in (CTRL_PORT, DATA_PORT):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("0.0.0.0", port))
        s.setblocking(False)
        sel.register(s, selectors.EVENT_READ, port)
        socks.append(s)
        if port == CTRL_PORT:
            reply_sock = s

    pkts: list[bytes] = []
    last = [b""]
    stop = threading.Event()

    def react():
        while not stop.is_set():
            for key, _ in sel.select(timeout=0.3):
                try:
                    data, addr = key.fileobj.recvfrom(65535)
                except OSError:
                    continue
                if addr[0] != receiver:
                    continue
                if key.data == CTRL_PORT and len(data) == 34 and data[:2] == b"\x00\x02":
                    b = bytearray(data)
                    b[0:2] = b"\x00\x04"
                    b[4:10] = client_mac
                    b[22:26] = bytes(int(x) for x in client_ip.split("."))
                    reply_sock.sendto(bytes(b), addr)
                elif key.data == DATA_PORT and data[:4] == b"MCST":
                    if int.from_bytes(data[8:10], "big") == 2 and data != last[0]:
                        pkts.append(data)
                        last[0] = data

    threading.Thread(target=react, daemon=True).start()
    gid = uuid.uuid4().hex
    try:
        yxc(receiver, "dist/setServerInfo",
            {"group_id": gid, "zone": [server_zone], "type": "add", "client_list": [client_ip]})
        yxc(client_ip, "dist/setClientInfo",
            {"group_id": gid, "zone": ["main"], "server_ip_address": receiver})
        yxc(receiver, "dist/startDistribution?num=1")
        time.sleep(seconds)
    finally:
        try:
            yxc(receiver, "dist/stopDistribution?num=9")
            yxc(receiver, "dist/setServerInfo",
                {"group_id": gid, "zone": [server_zone], "type": "remove",
                 "client_list": [client_ip]})
        except Exception:  # noqa: BLE001
            pass
        stop.set()
        time.sleep(0.3)
        sel.close()
        for s in socks:
            s.close()
    return pkts


def analyze(pkts: list[bytes]) -> dict:
    if not pkts:
        return {"n": 0}
    payloads = [bytes(p[0x98:]) for p in pkts]  # ciphertext: after 120-byte header + seed + IV
    blob = b"".join(payloads)
    ent = -sum((c / len(blob)) * math.log2(c / len(blob)) for c in Counter(blob).values())
    xs = struct.unpack(f"<{len(blob) // 2}h", blob[: len(blob) // 2 * 2])
    m = sum(xs) / len(xs)
    ac = sum((xs[k] - m) * (xs[k + 1] - m) for k in range(len(xs) - 1)) / (
        sum((v - m) ** 2 for v in xs) or 1
    )
    uniq = len(set(payloads))
    return {
        "n": len(pkts),
        "unique_ratio": uniq / len(pkts),
        "entropy": ent,
        "autocorr": ac,
        "sizes": len({len(p) for p in pkts}),
        "payloads": payloads,
    }


# ---- orchestration ------------------------------------------------------

def play_loop(path: Path, stop: threading.Event) -> None:
    while not stop.is_set():
        subprocess.run(["afplay", str(path)], check=False)  # noqa: S603, S607


def run_signal(name: str, path: Path, args) -> dict:
    print(f"\n=== signal: {name} ===")
    stop = threading.Event()
    if args.external_source:
        print(f"  (external source: make sure the tone is PLAYING into {args.input})")
    else:
        player = threading.Thread(target=play_loop, args=(path, stop), daemon=True)
        player.start()
        time.sleep(2)  # let audio reach the receiver
    pkts = capture(args.receiver, args.client_ip, bytes.fromhex(args.client_mac), args.seconds,
                   args.server_zone)
    stop.set()
    r = analyze(pkts)
    if not r["n"]:
        if args.external_source:
            print(f"  NO AUDIO captured — is the tone still playing and is {args.input} selected?")
        else:
            print("  NO AUDIO captured — is HDMI1 selected and is macOS output the receiver?")
        return r
    print(f"  packets={r['n']} unique_ratio={r['unique_ratio']:.2f} "
          f"entropy={r['entropy']:.3f} autocorr={r['autocorr']:.3f} sizes={r['sizes']}")
    return r


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--receiver", required=True)
    ap.add_argument("--client-ip", required=True)
    ap.add_argument("--client-mac", required=True)
    ap.add_argument("--seconds", type=int, default=12)
    ap.add_argument("--input", default="hdmi1",
                    help="receiver input to distribute (e.g. hdmi1, hdmi2); the tone must be on it")
    ap.add_argument("--server-zone", default="main",
                    help="zone that serves the Link stream (main or zone2)")
    ap.add_argument("--external-source", action="store_true",
                    help="tone is played by another device (e.g. Shield over HDMI); skip afplay")
    args = ap.parse_args()

    tones = gen_tones()
    print(f"test signals ready in {TONE_DIR}/")

    try:
        yxc("127.0.0.1", "system/getDeviceInfo")
    except Exception:  # noqa: BLE001
        print("WARNING: no YXC responder on 127.0.0.1:80 — the master validates a "
              "client by fetching getFeatures from it, so this host must answer YXC there.")
    try:
        recv_in = yxc(args.receiver, "main/getStatus").get("input")
    except Exception:  # noqa: BLE001
        recv_in = None
    if recv_in != args.input:
        print(f"WARNING: receiver input is {recv_in!r}, not {args.input!r} — "
              f"select {args.input} (the input your tone source is wired to) first.")

    # Decisive test: the 1 kHz sine.
    sine = run_signal("sine_1khz (decisive)", tones["sine_1khz.wav"], args)
    # Second session, same tone: does identical plaintext -> identical ciphertext?
    sine2 = run_signal("sine_1khz (2nd session)", tones["sine_1khz.wav"], args)

    print("\n" + "=" * 60 + "\nVERDICT")
    if not sine.get("n"):
        print("  Inconclusive — no audio. Fix the HDMI/output setup and re-run.")
        return 1
    plain = sine["unique_ratio"] < 0.5 or sine["autocorr"] > 0.2
    cross = 0.0
    if sine2.get("n"):
        overlap = set(sine["payloads"]) & set(sine2["payloads"])
        cross = len(overlap) / min(len(sine["payloads"]), len(sine2["payloads"]))
    if plain:
        print("  PLAIN COMPRESSED CODEC — a stationary tone produced repeating frames.")
        print("  => unexpected: Link normally encrypts (see docs, 'Link audio encryption').")
    elif cross > 0.3:
        print(f"  Ciphertext repeats across sessions (overlap {cross:.0%}) with a fixed tone")
        print("  => keystream is FIXED, not per-session (reproducible even if encrypted).")
    else:
        print("  Likely ENCRYPTED — a pure tone still yields all-unique, high-entropy")
        print(f"  and no cross-session repetition (overlap {cross:.0%}).")
        print("  => expected: AES-128-CBC with a fresh IV per packet. Decrypt with")
        print("     scripts/link_decrypt.py (see docs, 'Link audio encryption').")
    print("=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())

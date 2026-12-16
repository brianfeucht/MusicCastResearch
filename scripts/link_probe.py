#!/usr/bin/env python3
"""Drive a real MusicCast master to stream Link audio, and capture it.

This is the reference implementation of the reverse-engineered MusicCast Link
audio handshake (see docs/protocol-notes.md → Distribution). It:

  1. Forms a group over YXC (no phone app): setServerInfo(add) and
     GET startDistribution?num=1 on the master. No YXC server is needed on this
     host (observed on RX-V6A fw 1.80, see docs/protocol-notes.md).
  2. Listens on the Link control port (default 51300) for the master's 34-byte
     "hello" (opcode 0x0002) and answers it with the same packet using opcode
     **0x0004** and this host's MAC/IP — the key that makes the master stream.
  3. Captures the MCST-framed audio on the data port (default 51301), de-dupes
     the 2x-redundant packets, and reports rate/size. Optionally writes the raw
     (still MCST-framed) stream to --out for offline analysis.
  4. Tears the group down: stopDistribution, setServerInfo(remove), then
     setServerInfo with an empty group_id. Without that last call the master
     stays `role: server, status: working` with an empty client list.

WARNING: this mutates a real receiver's distribution state (and briefly makes it
a group server). It restores role=none on exit. Only run against hardware you
control.

    ./scripts/link_probe.py --receiver 192.0.2.10 --client-ip 192.0.2.20 \
        --client-mac AABBCCDDEEFF --seconds 20 --out /tmp/mcst.bin
"""

from __future__ import annotations

import argparse
import json
import selectors
import socket
import sys
import threading
import time
import urllib.request
import uuid
from pathlib import Path

CTRL_PORT = 51300
DATA_PORT = 51301
HELLO_OPCODE = b"\x00\x02"
REPLY_OPCODE = b"\x00\x04"
MCST_MAGIC = b"MCST"


def yxc(host: str, path: str, body: dict | None = None) -> dict:
    url = f"http://{host}/YamahaExtendedControl/v1/{path}"
    data = json.dumps(body).encode() if body is not None else None
    with urllib.request.urlopen(url, data=data, timeout=6) as r:  # noqa: S310
        return json.loads(r.read().decode())


class Capture:
    def __init__(self, receiver: str, client_ip: str, client_mac: bytes, out) -> None:
        self.receiver = receiver
        self.client_ip_bytes = bytes(int(x) for x in client_ip.split("."))
        self.client_mac = client_mac
        self.out = out
        self.reply_sock: socket.socket | None = None
        self.sel = selectors.DefaultSelector()
        self.stop = threading.Event()
        self.audio_pkts = 0
        self.audio_bytes = 0
        self.timing = 0
        self.replied = False
        self._last = None

    def bind(self) -> None:
        for port in range(CTRL_PORT - 1, DATA_PORT + 6):
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("0.0.0.0", port))
            except OSError:
                continue
            s.setblocking(False)
            self.sel.register(s, selectors.EVENT_READ, port)
            if port == CTRL_PORT:
                self.reply_sock = s
        if self.reply_sock is None:
            raise SystemExit(f"could not bind control port {CTRL_PORT}")

    def _answer_hello(self, hello: bytes, addr) -> None:
        b = bytearray(hello)
        b[0:2] = REPLY_OPCODE
        b[4:10] = self.client_mac
        if len(b) >= 26:
            b[22:26] = self.client_ip_bytes
        self.reply_sock.sendto(bytes(b), addr)  # type: ignore[union-attr]
        self.replied = True
        print(f"  answered hello with opcode 0x0004 -> {addr}")

    def reactor(self) -> None:
        while not self.stop.is_set():
            for key, _ in self.sel.select(timeout=0.3):
                try:
                    data, addr = key.fileobj.recvfrom(65535)
                except OSError:
                    continue
                if addr[0] != self.receiver:
                    continue
                port = key.data
                if port == CTRL_PORT and len(data) == 34 and data[:2] == HELLO_OPCODE:
                    self._answer_hello(data, addr)
                elif port == DATA_PORT and data[:4] == MCST_MAGIC:
                    # audio data (type 2), dropping the 2x-redundant duplicate
                    if int.from_bytes(data[8:10], "big") == 2 and data != self._last:
                        self.audio_pkts += 1
                        self.audio_bytes += len(data)
                        if self.out:
                            self.out.write(len(data).to_bytes(2, "big") + data)
                        self._last = data
                elif port == DATA_PORT + 5:
                    self.timing += 1


def teardown(receiver: str, gid: str, zone: str, client_ip: str) -> list[str]:
    """Stop distribution and dissolve the group. Every step runs even if an earlier one fails."""
    errors = []
    steps = [
        ("dist/stopDistribution?num=9", None),
        ("dist/setServerInfo",
         {"group_id": gid, "zone": [zone], "type": "remove", "client_list": [client_ip]}),
        # Dissolves the group; returns the master to role "none".
        ("dist/setServerInfo", {"group_id": ""}),
    ]
    for path, body in steps:
        try:
            yxc(receiver, path, body)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{path}: {exc}")
    return errors


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--receiver", required=True, help="Master receiver IP")
    ap.add_argument("--client-ip", required=True, help="This host's LAN IP")
    ap.add_argument("--client-mac", required=True, help="This host's MAC, 12 hex chars")
    ap.add_argument("--seconds", type=int, default=15, help="Capture duration")
    ap.add_argument("--out", help="Write de-duped MCST audio packets here (len-prefixed)")
    args = ap.parse_args()

    out = Path(args.out).open("wb") if args.out else None  # noqa: SIM115
    cap = Capture(args.receiver, args.client_ip, bytes.fromhex(args.client_mac), out)
    cap.bind()
    threading.Thread(target=cap.reactor, daemon=True).start()

    gid = uuid.uuid4().hex
    print(f"group_id={gid}; capturing {args.seconds}s from {args.receiver}")
    started = time.monotonic()
    try:
        yxc(args.receiver, "dist/setServerInfo",
            {"group_id": gid, "zone": ["main"], "type": "add", "client_list": [args.client_ip]})
        yxc(args.receiver, "dist/startDistribution?num=1")
        time.sleep(args.seconds)
    finally:
        for err in teardown(args.receiver, gid, "main", args.client_ip):
            print(f"  teardown error: {err}", file=sys.stderr)
        cap.stop.set()
        time.sleep(0.4)
        if out:
            out.close()
        dur = time.monotonic() - started
        kbps = cap.audio_bytes * 8 / 1000 / dur if dur else 0
        print(f"\nreplied={cap.replied} audio_pkts(deduped)={cap.audio_pkts} "
              f"bytes={cap.audio_bytes} timing={cap.timing}  ~{kbps:.0f} kbit/s over {dur:.0f}s")
        if args.out:
            print(f"raw MCST audio written to {args.out}")
    return 0 if cap.replied else 1


if __name__ == "__main__":
    sys.exit(main())

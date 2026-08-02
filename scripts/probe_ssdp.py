#!/usr/bin/env python3
"""Send an SSDP M-SEARCH and print what answers.

Verifies that a MusicCast device is discoverable, and is the quickest way to tell
a network problem apart from a device one: if nothing answers, the network is
filtering multicast; a Yamaha answers with `X-YXC-*` extension headers.

    ./scripts/probe_ssdp.py                       # search for everything
    ./scripts/probe_ssdp.py --st upnp:rootdevice  # a specific target
    ./scripts/probe_ssdp.py --host 192.0.2.10     # unicast a single device
"""

from __future__ import annotations

import argparse
import socket
import sys
import time

MULTICAST_ADDR = "239.255.255.250"
MULTICAST_PORT = 1900


def build_msearch(search_target: str, mx: int, host: str, unicast: bool = False) -> bytes:
    """Build an M-SEARCH request.

    UPnP Device Architecture 1.1 defines two forms, and they differ in more
    than the destination address:

      * multicast — ``HOST`` is the SSDP multicast group, and ``MX`` gives the
        device a window to jitter its reply within so that every device on the
        segment does not answer at once.
      * unicast — ``HOST`` is the *target device's* address, and ``MX`` must be
        omitted entirely. There is no flood to avoid when asking one device, so
        it replies immediately.

    Sending MX on a unicast probe is the common mistake; it asks a single
    device to delay a reply for no reason.
    """
    lines = [
        "M-SEARCH * HTTP/1.1",
        f"HOST: {host}:{MULTICAST_PORT}",
        'MAN: "ssdp:discover"',
    ]
    if not unicast:
        lines.append(f"MX: {mx}")
    lines.extend([f"ST: {search_target}", "", ""])
    return "\r\n".join(lines).encode()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--st", default="ssdp:all", help="Search target")
    parser.add_argument("--mx", type=int, default=2, help="Max response delay")
    parser.add_argument("--timeout", type=float, default=5.0, help="Listen duration")
    parser.add_argument("--host", help="Unicast to this address instead of multicast")
    parser.add_argument("--yamaha-only", action="store_true", help="Only show MusicCast replies")
    args = parser.parse_args()

    target = args.host or MULTICAST_ADDR
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 4)
    sock.settimeout(0.5)
    unicast = args.host is not None
    sock.sendto(build_msearch(args.st, args.mx, target, unicast), (target, MULTICAST_PORT))

    print(f"M-SEARCH ST={args.st} -> {target}:{MULTICAST_PORT}, listening {args.timeout}s\n")

    deadline = time.monotonic() + args.timeout
    seen = 0
    while time.monotonic() < deadline:
        try:
            data, addr = sock.recvfrom(65535)
        except TimeoutError:
            continue
        text = data.decode("utf-8", errors="replace")
        if args.yamaha_only and "YXC" not in text.upper():
            continue
        seen += 1
        print(f"--- reply {seen} from {addr[0]}:{addr[1]} ---")
        print(text.strip())
        print()

    sock.close()
    if seen == 0:
        print("No replies. Check that the service is running and multicast is not filtered.")
        return 1
    print(f"{seen} repl{'y' if seen == 1 else 'ies'} received.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
